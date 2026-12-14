"""Бриф клиента: список полей, проверка и слияние по частям.

Поля совпадают с BRIEF_FIELDS в web/src/api/types.ts и таблицей docs/ARCHITECTURE.md («Бриф клиента»).
Контакты это персональные данные (152-ФЗ): только на сервере в России, в облачный бриф не уходят никогда.
"""
import hashlib
import re
from urllib.parse import urlsplit

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from echo_api import pii
from echo_api.models import Brief, Client, DeletionRequest, Site, now

FIELDS = (
    "company",
    "services",
    "price_note",
    "experience",
    "sources",
    "topic",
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
LIMITS = {"company": 200, "contact_name": 200, "contact_phone": 50, "contact_email": 200, "price_note": 2000,
          "topic": 1000}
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
        value = pii.unify_lines(pii.strip_invisible(_CONTROL.sub("", value))).strip()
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


# ---------- облачный бриф (Issue #96, решение 20, docs/CONTENT-QUALITY.md раздел 9) ----------
# Порядок и заголовки фиксированы: файл content/<клиент>/brief-public.md должен совпадать с text байт в байт,
# тогда brief_sha карточки статьи (первые 12 знаков sha256 файла) сверяется с кабинетом.
PUBLIC_SECTIONS = (
    ("company", "Компания"),
    ("services", "Услуги и товары"),
    ("price_note", "Цены"),
    ("experience", "Опыт компании"),
    ("sources", "Разрешенные источники фактов"),
    ("topic", "Тематика"),
    ("audience", "Клиенты"),
    ("regions", "Регионы"),
    ("competitors", "Конкуренты"),
    ("goal", "Цель"),
    ("tone", "Тон текстов"),
    ("banned_words", "Запретные слова и обещания"),
    ("facts", "Факты и ограничения"),
)
REQUIRED = ("company", "services", "regions")
# Поля с названиями компаний и городов: имя из словаря рядом с заглавным словом («Салон Анна», «Город Владимир») там не
# ловим, иначе бриф с названием по имени нельзя выгрузить (находку нечем снять). Остальные правила ФИО действуют.
NAME_FREE_FIELDS = frozenset({"company", "regions", "competitors"})
assert {k for k, _ in PUBLIC_SECTIONS} == CLOUD_FIELDS
SHA_LEN = 12


def site_domain(db: Session, client_id) -> str | None:
    """Домен сайта клиента (публичные данные) для строки `domain:` брифа. Нет сайта или адрес не разобрать: None."""
    url = db.scalar(select(Site.url).where(Site.client_id == client_id))
    if not url:
        return None
    try:
        host = urlsplit(url if "//" in url else "//" + url).hostname
    except ValueError:
        return None
    if not host or not re.fullmatch(r"[a-z0-9.-]+\.[a-z0-9-]{2,}", host):
        return None
    return host


# Настройки, которые scripts/check_articles.py читает из файла брифа построчно: в тексте клиента они не действуют.
# Правило то же, что в scripts/check_articles.py (brief_domain, brief_channels), но с запасом: любой пробел, кроме
# перевода строки, и без учета регистра. Переводы строки к этому моменту единые, невидимые знаки удалены.
_SETTING_LINE = re.compile(r"(?im)^([^\S\n]*[-*]?[^\S\n]*(?:domain|домен|сайт|channels|каналы)\s*:)")


def public_text(data: dict, domain: str | None = None) -> str:
    """Текст облачного брифа: только поля белого списка, детерминированно (одни данные дают одни байты)."""
    lines = ["# Облачный бриф", ""]
    if domain:
        lines += [f"domain: {domain}", ""]
    for key, title in PUBLIC_SECTIONS:
        value = (data.get(key) or "").strip()
        if value:
            value = pii.strip_invisible(value)  # текст клиента не переписываем (NFKC только в копии для поиска ПДн)
            lines += [f"## {title}", "", _SETTING_LINE.sub(r"\\\1", value), ""]
    return "\n".join(lines)


def public_full_sha(text: str) -> str:
    """Полный sha256: им владелец подтверждает версию. Короткий хеш подбирается за секунды (пара текстов с равными
    12 знаками), поэтому допуск по нему недопустим."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def public_sha(text: str) -> str:
    """brief_sha карточки статьи: подсказка проверяющему, не допуск."""
    return public_full_sha(text)[:SHA_LEN]


def cloud_findings(data: dict) -> list[dict]:
    """Находки автопроверки ПДн по полям облачного брифа: [{field, kind}], без самих фрагментов."""
    out = []
    for key, _ in PUBLIC_SECTIONS:
        for kind in pii.kinds(data.get(key) or "", names=key not in NAME_FREE_FIELDS):
            out.append({"field": key, "kind": kind})
    return out


def deletion_pending(db: Session, client_id) -> bool:
    """У клиента действующая заявка на удаление данных (new, approved или done, решение 79): облачный бриф не
    выгружается за пределы России. Отозванная (withdrawn) и отклоненная (declined) заявки выгрузку не закрывают.
    done закрывает: исполнение идет по шагам, строка клиента с брифом может еще существовать."""
    closing = ("new", "approved", "done")
    return db.scalar(select(DeletionRequest.id).where(DeletionRequest.client_id == client_id,
                                                      DeletionRequest.status.in_(closing))) is not None


def public_state(db: Session, client_id, row: Brief | None = None) -> dict:
    """Что получит ИИ-автор. ready: заполнены обязательные поля и автопроверка ничего не нашла.
    approved: владелец просмотрел именно эту версию (approved_sha совпадает с текущей).
    deletion_pending: есть действующая или исполненная заявка на удаление, просмотр и выгрузка закрыты (409)."""
    row = row if row is not None else db.get(Brief, client_id)
    data = row.data if row else {}
    text = public_text(data, site_domain(db, client_id))
    full = public_full_sha(text)
    findings = cloud_findings(data)
    missing = [k for k in REQUIRED if not (data.get(k) or "").strip()]
    return {
        "text": text,
        "sha": full[:SHA_LEN],
        "full_sha": full,
        "findings": findings,
        "missing": missing,
        "ready": not findings and not missing,
        "approved": bool(row and row.approved_sha and row.approved_sha == full),
        "approved_at": row.approved_at.isoformat() if row and row.approved_at and row.approved_sha == full else None,
        "exported_sha": row.exported_sha[:SHA_LEN] if row and row.exported_sha else None,
        "exported_at": row.exported_at.isoformat() if row and row.exported_at else None,
        "deletion_pending": deletion_pending(db, client_id),
    }


def _locked(db: Session, client_id) -> Brief:
    # Строка клиента FOR SHARE до проверки заявки: подача заявки берет ее FOR UPDATE (deletion_routes.create),
    # поэтому заявка и выгрузка идут по очереди, а не «проверили, заявка пришла, выгрузили» (приемка PR 369).
    db.execute(select(Client.id).where(Client.id == client_id).with_for_update(read=True))
    row = db.scalar(select(Brief).where(Brief.client_id == client_id).with_for_update())
    if row is None:
        raise BriefError("no_brief")
    return row


def _check_ready(db: Session, row: Brief, sha: str) -> dict:
    """Общая проверка для просмотра и выгрузки. Порядок кодов: версия устарела, пусто, найдены ПДн."""
    state = public_state(db, row.client_id, row)
    if not isinstance(sha, str) or sha != state["full_sha"]:
        raise BriefError("stale")  # бриф изменился после того, как владелец его открыл
    if state["missing"]:
        raise BriefError("incomplete")
    if state["findings"]:
        raise BriefError("pii_found")
    return state


def approve_public(db: Session, client_id, user_id, sha: str) -> dict:
    """Владелец просмотрел облачный бриф версии sha (полный sha256).
    Только версия без находок и с обязательными полями."""
    row = _locked(db, client_id)
    if deletion_pending(db, client_id):
        raise BriefError("deletion_pending")
    _check_ready(db, row, sha)
    row.approved_sha, row.approved_at, row.approved_by = sha, now(), user_id
    db.flush()
    return public_state(db, client_id, row)


def export_public(db: Session, client_id, sha: str) -> dict:
    """Отдать текст облачного брифа для файла content/<клиент>/brief-public.md и записать дату выгрузки.
    Только версия, которую владелец просмотрел (approved_sha совпадает) и которая снова прошла автопроверку."""
    row = _locked(db, client_id)
    if deletion_pending(db, client_id):
        raise BriefError("deletion_pending")
    state = _check_ready(db, row, sha)
    if row.approved_sha != sha:
        raise BriefError("not_approved")
    row.exported_sha, row.exported_at = sha, now()
    db.flush()
    return {**public_state(db, client_id, row), "text": state["text"]}
