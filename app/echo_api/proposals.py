"""Версии предложения по аудиту. Исходные данные берутся только из сохраненной проверки сайта."""

import re
import unicodedata
import uuid
from datetime import UTC, datetime

from pydantic import BaseModel, ConfigDict, Field, StrictStr, field_validator
from sqlalchemy import CheckConstraint, DateTime, ForeignKey, String, UniqueConstraint, func, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, Session, mapped_column

from echo_api import access, audit_leads
from echo_api.audit_leads import LeadError
from echo_api.database import Base
from echo_api.models import AppUser, AuditReport, now


class AuditProposal(Base):
    __tablename__ = "audit_proposal"
    __table_args__ = (
        UniqueConstraint("audit_report_id", "version", name="uq_audit_proposal_report_version"),
        CheckConstraint("version > 0", name="ck_audit_proposal_version"),
        CheckConstraint("(approved_at IS NULL) = (approved_by IS NULL)", name="ck_audit_proposal_approval"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    audit_report_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("audit_report.id", ondelete="CASCADE"))
    version: Mapped[int]
    source: Mapped[dict] = mapped_column(JSONB)
    content: Mapped[dict] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    author: Mapped[str] = mapped_column(String(200))
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    approved_by: Mapped[str | None] = mapped_column(String(200))


_DIGIT_WORD = (
    r"(?:ноль|один|два|три|четыре|пять|шесть|семь|восемь|девять|"
    r"zero|one|two|three|four|five|six|seven|eight|nine)"
)
_CONTACT = re.compile(
    r"@|"
    r"(?:mailto|tel|tg|whatsapp):|"
    r"(?<!\w)(?:t\s*\.\s*me|telegram\.me|vk\.(?:com|ru|me)|wa\s*\.\s*me|whatsapp\.com|ok\.ru|max\.ru)\b|"
    r"(?<!\w)(?:telegram|вк|vk)\s*:\s*[\w@]|"
    r"\b(?:at|собака)\b[\s)\]]+[\w-]+[\s(\[]*(?:\.|\b(?:dot|точка)\b)[\s)\]]*[\w-]+|"
    # Имя до (a) целиком состоит из этих знаков. После точки или дефиса заново искать его не нужно.
    r"(?<![\w.-])[\w.-]+\s*\(a\)\s*[\w-]+\s*(?:\.|\b(?:dot|точка)\b)\s*[\w-]+|"
    r"(?<!\d)(?:\+\d(?:[\s().-]*\d){9,14}|[78](?:[\s().-]*\d){10}|"
    r"\(?\d{3}\)?[\s.-]*\d{3}[\s.-]*\d{2}[\s.-]*\d{2}|\d{2}(?:[\s.-]+\d{2}){4})(?!\d)|"
    rf"(?<!\w)(?:{_DIGIT_WORD}[\s,.-]+){{9}}{_DIGIT_WORD}(?!\w)",
    re.IGNORECASE,
)


def _has_contact(value: str) -> bool:
    # Проверяем также неразрывные пробелы, невидимые разделители и типографские дефисы.
    # В сам снимок попадает исходный текст сотрудника.
    normalized = unicodedata.normalize("NFKC", value)
    visible = "".join(c for c in normalized if unicodedata.category(c) != "Cf")
    return _CONTACT.search(re.sub("[‐‑‒–—−]", "-", visible)) is not None


class ProposalContent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_lead_at: StrictStr = Field(min_length=1, max_length=64, exclude=True)
    package: StrictStr = Field(min_length=1, max_length=200)
    prerequisites: StrictStr = Field(min_length=1, max_length=1200)
    validity: StrictStr = Field(min_length=1, max_length=200)
    conclusion: StrictStr = Field(min_length=1, max_length=2000)
    terms: StrictStr = Field(min_length=1, max_length=2000)
    duration: StrictStr = Field(min_length=1, max_length=200)
    scope: StrictStr = Field(min_length=1, max_length=2000)
    price: StrictStr = Field(min_length=1, max_length=120)
    first_month_plan: StrictStr = Field(min_length=1, max_length=3000)

    @field_validator("*", mode="before")
    @classmethod
    def clean(cls, value):
        if not isinstance(value, str):
            return value
        value = value.strip()
        if "\x00" in value or _has_contact(value):
            raise ValueError("В предложении не должно быть контактных данных")
        return value


# Из результата проверки переносим только идентификатор и статус. Тексты страниц, разметка, адреса
# отдельных страниц и значения из полей отчета могут содержать персональные данные.
_CHECKS = (
    ("response", "search", "Доступность главной страницы", "Ответ главной страницы"),
    ("https", "search", "Защищенное соединение (HTTPS)", "Сертификат и перенаправление сайта"),
    ("robots", "search", "Правила для поисковых роботов", "Файл robots.txt"),
    ("sitemap", "search", "Карта сайта", "Файл sitemap.xml"),
    ("noindex", "search", "Разрешение индексировать главную", "Директивы в ответе и коде главной страницы"),
    ("geo_ai_bots", "ai", "Правила для роботов нейросетей", "Файл robots.txt"),
    ("geo_text_in_html", "ai", "Доступность текста главной", "Исходный код главной страницы"),
    ("geo_structured_data", "ai", "Структурированная разметка", "Исходный код главной страницы"),
    ("geo_structure", "ai", "Структура заголовков", "Разметка проверенных страниц"),
)
_STATUSES = ("ok", "problem", "no_data")
_LIMITS = (
    "Источник данных — сохраненная техническая проверка сайта Echo AI.",
    "Регион поиска и период внешнего наблюдения не заданы.",
    "Диагностика фиксирует состояние сайта на дату проверки. Позиции, показы, переходы и цитирования не измерялись.",
)


def _snapshot(row: AuditReport) -> dict:
    result = row.result or {}
    raw_checks = result.get("checks")
    checks = {
        check["id"]: check.get("status")
        for check in raw_checks
        if isinstance(check, dict) and isinstance(check.get("id"), str)
    } if isinstance(raw_checks, list) else {}
    findings = []
    for ident, area, title, source in _CHECKS:
        status = checks.get(ident)
        findings.append({
            "area": area, "title": title, "status": status if status in _STATUSES else "no_data",
            "summary": source,
        })
    pages = result.get("pages")
    checked = pages.get("checked") if isinstance(pages, dict) and pages.get("status") == "ok" else None
    return {
        "site": row.host,
        "checked_at": row.checked_at.isoformat() if row.checked_at else None,
        "page_sample": checked if type(checked) is int and checked >= 0 else None,
        "findings": findings,
        "limits": list(_LIMITS),
    }


def _lead(db: Session, report_id: uuid.UUID) -> AuditReport:
    row = audit_leads.active_lead(db, report_id)
    if not audit_leads.workable(row) or row.lead_status not in ("in_work", "done"):
        raise LeadError("proposal_unavailable", 409)
    if row.status != "done" or not isinstance(row.result, dict) or not row.result:
        raise LeadError("not_ready", 409)
    return row


def _name(actor: AppUser) -> str:
    name = " ".join(actor.display_name.split())
    return name if name and not _has_contact(name) else "Сотрудник Echo AI"


def _safe_version(row: AuditProposal) -> bool:
    # Старые версии неизменяемы. Не выдаем в кабинет, на утверждение и печать
    # снимки, которые больше не проходят проверку контактов.
    return not any(_has_contact(value) for value in (row.author, row.approved_by, *row.content.values())
                   if isinstance(value, str))


def _view(row: AuditProposal) -> dict:
    return {
        "id": str(row.id), "version": row.version, "status": "approved" if row.approved_at else "draft",
        "created_at": row.created_at.astimezone(UTC).isoformat(), "author": row.author,
        "approved_at": row.approved_at.astimezone(UTC).isoformat() if row.approved_at else None,
        "approved_by": row.approved_by, "source": row.source, "content": row.content,
    }


def list_versions(db: Session, report_id: uuid.UUID, enabled: bool) -> dict:
    lead = _lead(db, report_id)
    if not enabled:
        return {
            "enabled": False, "lead_at": lead.lead_at.isoformat(), "items": [], "hidden_versions": [],
            "source": {"site": lead.host, "checked_at": None, "page_sample": None, "findings": [], "limits": []},
        }
    visible, hidden = [], []
    for row in db.scalars(select(AuditProposal).where(AuditProposal.audit_report_id == lead.id)
                          .order_by(AuditProposal.version.desc())):
        if _safe_version(row):
            visible.append(_view(row))
        else:
            hidden.append(row.version)
    return {
        "enabled": True, "lead_at": lead.lead_at.isoformat(),
        "items": visible,
        "hidden_versions": hidden,
        "source": _snapshot(lead),
    }


def create_version(db: Session, actor: AppUser, report_id: uuid.UUID, content: ProposalContent, enabled: bool) -> dict:
    lead = _lead(db, report_id)
    if not enabled:
        raise LeadError("proposals_disabled", 503)
    # После отзыва согласия к тому же отчету может относиться уже другая заявка.
    if lead.lead_at.isoformat() != content.expected_lead_at:
        raise LeadError("lead_changed", 409)
    # active_lead держит блокировку заявки до фиксации версии. Одновременные сохранения идут по очереди.
    latest = db.scalar(select(func.max(AuditProposal.version)).where(AuditProposal.audit_report_id == lead.id))
    row = AuditProposal(
        audit_report_id=lead.id, version=(latest or 0) + 1,
        source=_snapshot(lead), content=content.model_dump(), author=_name(actor),
    )
    db.add(row)
    db.flush()
    access.audit(db, actor, "audit_proposal.create", row.id, report_id=str(lead.id), version=row.version)
    data = _view(row)
    db.commit()
    return data


def approve_version(db: Session, actor: AppUser, report_id: uuid.UUID, proposal_id: uuid.UUID, enabled: bool) -> dict:
    lead = _lead(db, report_id)
    if not enabled:
        raise LeadError("proposals_disabled", 503)
    row = db.scalar(select(AuditProposal).where(
        AuditProposal.audit_report_id == lead.id, AuditProposal.id == proposal_id,
    ).execution_options(populate_existing=True))
    if row is None or not _safe_version(row):
        raise LeadError("not_found", 404)
    if row.approved_at is None:
        row.approved_at, row.approved_by = now(), _name(actor)
        access.audit(db, actor, "audit_proposal.approve", row.id, report_id=str(lead.id), version=row.version)
    data = _view(row)
    db.commit()
    return data
