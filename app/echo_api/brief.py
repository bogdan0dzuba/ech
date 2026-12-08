"""Бриф клиента: список полей, проверка и слияние по частям.

Поля совпадают с BRIEF_FIELDS в web/src/api/types.ts и таблицей docs/ARCHITECTURE.md («Бриф клиента»).
Контакты это персональные данные (152-ФЗ): только на сервере в России, в облачный бриф не уходят никогда.
"""
import re

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from echo_api.models import Brief, now

FIELDS = (
    "company",
    "services",
    "price_note",
    "audience",
    "regions",
    "competitors",
    "tone",
    "banned_words",
    "facts",
    "goal",
    "contact_name",
    "contact_phone",
    "contact_email",
)
PII_FIELDS = frozenset({"contact_name", "contact_phone", "contact_email"})
# Белый список для облачного брифа (Issue #16): новое поле по умолчанию НЕ уходит. Автопроверка свободного текста на ПДн
# и просмотр владельцем остаются обязательными, это только первая ступень.
CLOUD_FIELDS = frozenset(FIELDS) - PII_FIELDS
LIMITS = {"company": 200, "contact_name": 200, "contact_phone": 50, "contact_email": 200, "price_note": 2000}
DEFAULT_LIMIT = 5000
MAX_TOTAL = 40000
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


class BriefError(ValueError):
    """code: unknown_field, bad_value, too_long, too_large."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


def clean(patch) -> dict:
    """Проверить часть брифа. Пустая строка значит «очистить поле». Неизвестные поля отклоняются."""
    if not isinstance(patch, dict):
        raise BriefError("bad_value")
    out = {}
    for key, value in patch.items():
        if key not in FIELDS:
            raise BriefError("unknown_field")
        if not isinstance(value, str):
            raise BriefError("bad_value")
        try:
            value.encode("utf-8")  # одиночные суррогаты (\ud800) база не примет
        except UnicodeEncodeError:
            raise BriefError("bad_value") from None
        value = _CONTROL.sub("", value).replace("\r\n", "\n").strip()
        if len(value) > LIMITS.get(key, DEFAULT_LIMIT):
            raise BriefError("too_long")
        out[key] = value
    return out


def get(db: Session, client_id) -> Brief | None:
    return db.get(Brief, client_id)


def save(db: Session, client_id, user_id, patch) -> Brief:
    """Слить часть в бриф клиента. client_id только из сессии вызывающего.

    Строка блокируется (FOR UPDATE), чтобы две одновременные правки разных полей не затерли друг друга.
    Первое сохранение одновременно из двух вкладок: проигравший повторяет попытку один раз.
    """
    patch = clean(patch)
    for attempt in (1, 2):
        row = db.scalar(select(Brief).where(Brief.client_id == client_id).with_for_update())
        data = dict(row.data) if row else {}
        for key, value in patch.items():
            if value:
                data[key] = value
            else:
                data.pop(key, None)
        if sum(len(v) for v in data.values()) > MAX_TOTAL:
            raise BriefError("too_large")
        if row is None:
            row = Brief(client_id=client_id, data=data)
            db.add(row)
        row.data, row.updated_at, row.updated_by = data, now(), user_id
        try:
            db.commit()
            return row
        except IntegrityError:
            db.rollback()
            if attempt == 2:
                raise
    raise RuntimeError("недостижимо")


def cloud_view(data: dict) -> dict:
    """Только поля из белого списка: основа облачного брифа (Issue #16)."""
    return {k: v for k, v in data.items() if k in CLOUD_FIELDS and v}


def view(row: Brief | None) -> dict:
    if row is None:
        return {"data": {}, "updated_at": None}
    return {"data": {k: v for k, v in row.data.items() if k in FIELDS}, "updated_at": row.updated_at.isoformat()}
