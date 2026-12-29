"""Записи открытого сообщества ВКонтакте для отчета продаж: сколько вышло за месяц и когда последняя (решение 1661).

Читает сервисным ключом приложения Echo AI: схема ВКонтакте называет его годным для wall.get, ключ сообщества стену не
читает. Ключ вводит суперадмин в «Ключи и боты», он хранится зашифрованным (таблица vk_reader_key):
наружу его не отдает ни ответ API, ни журнал.
Тексты записей не храним и не показываем: только даты и число подписчиков.
Тем же ключом узнаем номер сообщества по ссылке клиента (vk_page).
"""
import json
import re
import time
from datetime import UTC, date, datetime, timedelta

import httpx
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from echo_api import crypto, database
from echo_api.models import PlatformAuditLog, VkReaderKey, now
from echo_api.publishing.vk_channel import API_ROOT, API_VERSION

KIND, FIELD = "vk_service", "key"
AAD_CLIENT = "platform"  # ключ компании, а не клиента (как у ключей ИИ)
KEY_RE = re.compile(r"[A-Za-z0-9._-]{40,512}")
TIMEOUT = 5.0  # одно чтение
BUDGET = 15.0  # все запросы одного отчета; вместе с последним чтением помещается в запас audit_service.STALE_SECONDS
LIMIT = 4 * 1024 * 1024  # тексты сотни записей приходят вместе с датами
PAGE = 100  # записей за один запрос, больше метод не отдает
PROBE = {"owner_id": "-1", "count": "1"}  # сообщество разработчиков ВКонтакте: на нем проверяем, что ключ читает стены
NOT_SERVICE = frozenset((15, 27, 28, 1051))  # ключ другого вида: стену им не прочитать
AGAIN = frozenset((0, 1, 6, 9, 10))  # не ответил, сбой у ВКонтакте, слишком часто: через секунду спрашиваем еще раз
PAUSE = 1.0
BAD_KEY = frozenset((5, 27, 28, 1051))
CLOSED = frozenset((15, 18, 19, 30, 203))  # закрыто или удалено


class KeyRefused(ValueError):
    """code уходит в ответ API как {"error": code}: ни ключа, ни слов ВКонтакте в нем нет."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def _row(db: Session) -> VkReaderKey | None:
    return db.get(VkReaderKey, 1, populate_existing=True)


def _lock(db: Session) -> None:
    db.execute(text("SELECT pg_advisory_xact_lock(hashtext(:k))"), {"k": KIND})


def _call(key: str, method: str, params: dict, transport=None, until: float | None = None):
    """_ask с одним повтором после временного сбоя: один потерянный ответ не должен лишать отчет ВКонтакте."""
    until = time.monotonic() + BUDGET if until is None else until
    body, code = _ask(key, method, params, transport, until)
    if code in AGAIN and time.monotonic() + PAUSE < until:
        time.sleep(PAUSE)
        body, code = _ask(key, method, params, transport, until)
    return body, code


def _ask(key: str, method: str, params: dict, transport, until: float):
    """(ответ, None) или (None, код отказа ВКонтакте; 0: не ответил в срок или ответил непонятно). TIMEOUT у httpx это
    каждое чтение, а не весь запрос, поэтому тело читаем кусками до until."""
    raw = b""
    try:
        with httpx.Client(transport=transport, timeout=TIMEOUT, follow_redirects=False, trust_env=False) as client:
            if time.monotonic() >= until:
                return None, 0
            data = {"access_token": key, "v": API_VERSION, **params}
            with client.stream("POST", API_ROOT + method, data=data) as reply:
                for part in reply.iter_bytes():
                    raw += part
                    if len(raw) > LIMIT or time.monotonic() >= until:
                        return None, 0
                body = json.loads(raw) if reply.status_code == 200 else None
    except (httpx.HTTPError, ValueError, RecursionError):
        return None, 0
    if not isinstance(body, dict) or "response" not in body:
        error = body.get("error") if isinstance(body, dict) else None
        code = error.get("error_code") if isinstance(error, dict) else None
        return None, code if type(code) is int else 0
    return body["response"], None


def _audit(db: Session, actor, action: str) -> None:
    db.add(PlatformAuditLog(actor_user_id=actor.id, actor_role=actor.platform_role, action=action, detail={}))


def view(db: Session) -> dict:
    row = _row(db)
    if row is None:
        return {"configured": False}
    return {"configured": True, "key_hint": "…" + row.key_hint, "updated_at": row.updated_at.isoformat()}


def set_key(db: Session, actor, raw: str, transport=None) -> dict:
    """Ключ сохраняется, только если им уже удалось прочитать стену: иначе отчеты молча остались бы без ВКонтакте."""
    key = raw.strip()
    if not KEY_RE.fullmatch(key):
        raise KeyRefused("bad_key")
    _answer, code = _call(key, "wall.get", PROBE, transport)
    if code is not None:
        raise KeyRefused("key_invalid" if code == 5 else "not_service_key" if code in NOT_SERVICE else "vk_unavailable")
    _lock(db)
    row = _row(db)
    if row is None:
        row = VkReaderKey(id=1)
        db.add(row)
    row.key_enc, row.key_hint = crypto.encrypt(key, AAD_CLIENT, KIND, FIELD), key[-4:]
    row.updated_by, row.updated_at = actor.id, now()
    _audit(db, actor, "vk_key.set")
    db.commit()
    return view(db)


def remove(db: Session, actor) -> None:
    _lock(db)
    row = _row(db)
    if row is not None:
        _audit(db, actor, "vk_key.remove")
        db.delete(row)
        db.commit()


def rewrap_all(db: Session) -> tuple[int, int]:
    """После смены TOKEN_ENC_KEY: перешифровать ключ (как ai_keys.rewrap_all)."""
    return crypto.rewrap_rows(db, select(VkReaderKey), lambda _row: [("key_enc", AAD_CLIENT, KIND, FIELD)])


def _saved_key() -> str | None:
    with database.session_factory()() as db:
        row = _row(db)
        return crypto.decrypt(row.key_enc, AAD_CLIENT, KIND, FIELD) if row is not None else None


def _wall(key: str, number: int, whose: str, today: date, since: date, zone, transport, until):
    """(ok, дни записей по порядку, дошли ли до начала месяца) или (no_key, closed, no_data; номер отказа, False)."""
    ask = {"owner_id": "-%d" % number, "count": str(PAGE), "filter": whose}
    wall, code = _call(key, "wall.get", ask, transport, until)
    if code is not None:
        return "no_key" if code in BAD_KEY else "closed" if code in CLOSED else "no_data", code, False
    try:
        items, total = wall["items"], int(wall["count"])
        days = sorted(datetime.fromtimestamp(int(x["date"]), UTC).astimezone(zone).date() for x in items)
        pinned = sum(1 for x in items if x.get("is_pinned"))
    except (KeyError, TypeError, ValueError, OverflowError, AttributeError, OSError):
        return "no_data", [], False
    if days and days[-1] > today + timedelta(days=1) or total > 0 and not days:
        return "no_data", [], False  # даты из будущего или записи не отданы: такому ответу не верим
    # закрепленная запись стоит первой и бывает старой: по ней нельзя судить, дошли ли мы до начала месяца
    return "ok", days, total <= len(items) or sum(d <= since for d in days) > pinned


def community(key: str, name: str, transport=None, until: float | None = None) -> tuple[str, dict]:
    """("ok", открытое сообщество) или (статус activity, что о нем известно). Спрашиваем раньше стены: пустая стена
    человека не должна стать «сообществом без записей»."""
    club = re.fullmatch(r"(?:club|public|event)(\d+)", name)
    ask = {"group_id": club[1] if club else name, "fields": "members_count"}
    found, code = _call(key, "groups.getById", ask, transport, until)
    if code is None and not (isinstance(found, dict) and isinstance(found.get("groups"), list)):
        return "no_data", {}
    if code is not None or not found["groups"]:
        said = "no_key" if code in BAD_KEY else "not_group" if code in (None, 100, 113, 125) else "no_data"
        return said, {"code": code}
    group = found["groups"][0]
    number = group.get("id") if isinstance(group, dict) else None
    if type(number) is not int or number <= 0:
        return "no_data", {}
    if group.get("deactivated") or group.get("is_closed"):
        return "deleted" if group.get("deactivated") else "closed", {"name": name}
    return "ok", group


def activity(name: str, today: date, window: int, zone, until: float | None = None, transport=None) -> dict:
    """status: no_key (ключа нет или он отозван), not_group (человек или такого адреса нет), deleted,
    closed (записи закрыты), no_data (не ответил), ok.
    code: номер отказа ВКонтакте, причина видна команде.
    until: момент time.monotonic(), после которого не ждем."""
    until = time.monotonic() + BUDGET if until is None else until
    try:
        key = _saved_key()
    except crypto.CryptoError:  # ключ не читается: отчет выходит без ВКонтакте, а не падает
        key = None
    if key is None:
        return {"status": "no_key"}
    status, group = community(key, name, transport, until)
    if status != "ok":
        return {"status": status, **group}
    number = group["id"]
    since, members = today - timedelta(days=window), group.get("members_count")
    said, days, whole = _wall(key, number, "owner", today, since, zone, transport, until)
    if said != "ok":
        return {"status": said, "name": name, "code": days or 0}
    fresh = sum(d > since for d in days)
    quiet = whole and not fresh
    if quiet:  # администратор мог писать от себя: «тишина» только тогда, когда свежих записей нет ни от кого
        said, everyone, whole_ = _wall(key, number, "all", today, since, zone, transport, until)
        quiet = said == "ok" and whole_ and not any(d > since for d in everyone)
    return {"status": "ok", "name": name, "d30": fresh, "whole": whole, "quiet": quiet,
            "last": days[-1].isoformat() if days else None, "members": members if type(members) is int else None}


def post_numbers(number: int, ids: list[int], transport=None):
    """Отклик на записи нашего сообщества: {номер записи: {"views", "reactions", "comments", "reposts"}, "not_found"},
    а если стену не прочитать, код: no_key, closed, no_data. Берутся последние PAGE записей от имени сообщества."""
    try:
        key = _saved_key()
    except crypto.CryptoError:
        key = None
    if key is None:
        return "no_key"
    ask = {"owner_id": "-%d" % number, "count": str(PAGE), "filter": "owner"}
    wall, code = _call(key, "wall.get", ask, transport)
    if code is not None:
        return "no_key" if code in BAD_KEY else "closed" if code in CLOSED else "no_data"
    items = wall.get("items") if isinstance(wall, dict) else None
    if not isinstance(items, list):
        return "no_data"
    seen = {x.get("id"): x for x in items if isinstance(x, dict)}

    def count(post: dict, field: str) -> int | None:
        value = post.get(field)
        value = value.get("count") if isinstance(value, dict) else None
        return value if type(value) is int and value >= 0 else None

    return {n: {name: count(seen[n], field) for name, field in
                (("views", "views"), ("reactions", "likes"), ("comments", "comments"), ("reposts", "reposts"))}
            if n in seen else "not_found" for n in ids}
