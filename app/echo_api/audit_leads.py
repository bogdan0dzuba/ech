"""Заявки бесплатного аудита: срок хранения, удаление по отзыву, работа менеджера, версия согласия (Issue #202).

Контакт посетителя лежит в audit_report.contact_enc зашифрованным (crypto.py). Здесь правила его жизни:
- хранение не дольше RETENTION_DAYS (365) от lead_at: purge_expired обнуляет заявку (контакт, согласие, статус);
  запускают таймер echo-audit-retention (python -m echo_api.audit_retention) и общая очистка audit_service.housekeeping;
- удаление по отзыву согласия: erase (одна заявка) и erase_by_contact (все заявки человека по его контакту);
  отчет без привязки к клиенту удаляется целиком, привязанный (client_id) теряет только заявку;
- показ контакта менеджеру только по явному действию (reveal), каждый показ пишется в platform_audit_log;
- версия согласия, при которой сбор контактов включен: set_consent / disable_consent, запись в platform_audit_log.

Что НЕ попадает в platform_audit_log, журналы и ответы списка: значение контакта. В журнале id отчета, число
заявок, причина, даты. Модуль не импортирует audit_service: тот вызывает purge_expired из своей очистки.
"""
import re
import uuid
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import delete, func, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from echo_api import access, audit_source, crypto, hidden_projects, lead_mail
from echo_api.config import Settings
from echo_api.domain_names import shown_host
from echo_api.email_auth import normalize_email
from echo_api.models import AppUser, AuditMail, AuditReport, PlatformSetting, now

RETENTION_DAYS = 365  # контакт хранится не дольше (условие включения сбора, Issue #202)
KEEP = timedelta(days=RETENTION_DAYS)
REVOKE_WORKING_DAYS = 10  # отзыв согласия обрабатывается за 10 рабочих дней
STATUSES = ("new", "in_work", "done")
ERASE_REASONS = ("revocation", "other")
CONSENT_SETTING = "audit_consent_version"  # та же настройка читает audit_service.consent_version
RETENTION_BEAT = "audit_retention_last_run"  # отметка последнего прогона очистки: updated_at строки platform_setting
RETENTION_FRESH = timedelta(hours=48)  # сбор включается, только если очистка отработала не раньше
SCAN_LIMIT = 200_000  # предохранитель поиска по контакту: больше заявок за 365 дней не ожидается; при достижении ответ с incomplete
SCAN_BATCH = 500
VERSION_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
CHECKLIST = (
    ("consent_text", "Текст согласия и политика утверждены владельцем и называют телефон, имя в Telegram и почту, "
                     "версия равна consent.version сайта"),
    ("operator", "Уведомление РКН подано, реквизиты оператора опубликованы на сайте"),
    ("caddy_log", "Журнал ошибок Caddy не содержит ключ отчета (проверено на сервере)"),
    ("revocation", "Назначен тот, кто за 10 рабочих дней удаляет данные по отзыву («Продажи», «Настройки и отзыв согласия»)"),
)
CHECKLIST_KEYS = tuple(k for k, _ in CHECKLIST)
TELEGRAM_SINCE = "2026-12-28"  # с какой версии согласия форма сайта принимает имя в Telegram (решение 1795)
MANUAL = "manual"  # вместо версии согласия: человек обратился сам, заявку внес сотрудник (sales.add)


class LeadError(Exception):
    def __init__(self, code: str, status: int = 400):
        super().__init__(code)
        self.code, self.status = code, status


def _log(db: Session, actor: AppUser | None, action: str, object_id="", **detail) -> None:
    """Запись в platform_audit_log без значений контактов (access.audit: только id, числа, флаги, даты)."""
    access.audit(db, actor, action, object_id, **detail)


# ---------------------------------------------------------------- срок хранения

def purge_expired(db: Session, days: int = RETENTION_DAYS) -> int:
    """Обнулить заявки старше срока хранения. Возвращает число заявок. Сам отчет без заявки уберет общая очистка
    (audit_service.housekeeping, 30 дней). Одним оператором UPDATE: заявка, которую посетитель только что заменил
    или подал, не затрагивается (условие по lead_at проверяется в момент записи)."""
    cutoff = func.now() - text("interval '%d days'" % int(days))
    done = db.execute(
        update(AuditReport)
        .where(AuditReport.lead_at.is_not(None), AuditReport.lead_at < cutoff)
        .values(contact_kind=None, contact_enc=None, consent_version=None, lead_at=None, lead_status=None,
                page=None, is_test=False)
    ).rowcount
    if done:
        _log(db, None, "audit_lead.expire", "", count=done, retention_days=int(days))
    db.commit()
    return done


def beat(db: Session) -> None:
    """Отметка «очистка отработала»: без нее включить сбор контактов нельзя (таймер должен работать)."""
    stmt = insert(PlatformSetting).values(key=RETENTION_BEAT, value="ok", updated_by=None, updated_at=now())
    db.execute(stmt.on_conflict_do_update(index_elements=["key"], set_={
        "value": stmt.excluded.value, "updated_by": stmt.excluded.updated_by, "updated_at": stmt.excluded.updated_at}))
    db.commit()


def last_beat(db: Session) -> datetime | None:
    row = db.get(PlatformSetting, RETENTION_BEAT)
    return row.updated_at if row is not None else None


def retention_fresh(db: Session) -> bool:
    at = last_beat(db)
    if at is None:
        return False
    at = at if at.tzinfo else at.replace(tzinfo=UTC)
    return now() - at <= RETENTION_FRESH


# ---------------------------------------------------------------- список и показ

def mask(kind: str | None, value: str) -> str:
    """Опознавательный вид контакта без самого значения: @iv***, +7*******22."""
    if kind == "telegram":
        name = value.lstrip("@")
        return "@" + name[:2] + "***"
    digits = value.lstrip("+")
    return "+" + digits[:1] + "*" * max(len(digits) - 3, 1) + digits[-2:]


def can_recheck(row: AuditReport) -> bool:
    """У внесенной вручную заявки нет полного отчета: проверка сорвалась, сайт не открылся или страницы не обошли
    (в это время тот же сайт обходила другая проверка)."""
    if row.consent_version != MANUAL or row.status in ("queued", "running"):
        return False
    pages = (row.result or {}).get("pages") or {}
    return not (row.status == "done" and row.site_status == "ok" and pages.get("status") == "ok")


def lead_view(row: AuditReport, mail: AuditMail | None = None) -> dict:
    expires = row.lead_at + timedelta(days=RETENTION_DAYS) if row.lead_at else None
    contact = None
    readable = None
    if row.contact_enc is not None and expires and expires > now():
        try:
            contact = mask(row.contact_kind, crypto.decrypt(row.contact_enc, row.id, "audit", "contact"))
            readable = True
        except crypto.CryptoError:
            readable = False  # ключ не подошел: показать нельзя, но удалить заявку можно
    return {
        "id": str(row.id),
        "domain": shown_host(row.host),
        "lead_at": row.lead_at.isoformat() if row.lead_at else None,
        "expires_at": expires.isoformat() if expires else None,
        "status": row.lead_status,
        "contact_kind": row.contact_kind,
        "contact_masked": contact,
        "contact_readable": readable,
        "consent_version": row.consent_version,
        "report_status": row.status,
        "site_status": row.site_status,
        "can_recheck": can_recheck(row),
        "checked_at": row.checked_at.isoformat() if row.checked_at else None,
        "claimed": row.client_id is not None,
        "mail": lead_mail.view(mail) if readable else None,
        "page": audit_source.name(row.page) if audit_source.kept(row.consent_version) else None,
        "test": row.is_test,
    }


def _cursor(value: str | None):
    """«<микросекунды lead_at>.<uuid>» -> (datetime, uuid) или None."""
    if not value:
        return None
    try:
        micros, ident = value.split(".", 1)
        return datetime.fromtimestamp(int(micros) / 1_000_000, UTC), uuid.UUID(ident)
    except (ValueError, OverflowError, OSError):
        raise LeadError("bad_cursor", 422) from None


def list_leads(db: Session, status: str | None, before: str | None, limit: int, *, scope=None) -> dict:
    if status is not None and status not in STATUSES:
        raise LeadError("bad_status", 422)
    query = (select(AuditReport).where(AuditReport.lead_at.is_not(None))
             .order_by(AuditReport.lead_at.desc(), AuditReport.id.desc()).limit(limit + 1))
    if scope is not None:
        query = query.where(AuditReport.id.in_(scope))
    if status:
        query = query.where(AuditReport.lead_status == status)
    cur = _cursor(before)
    if cur is not None:
        at, ident = cur
        query = query.where((AuditReport.lead_at < at) | ((AuditReport.lead_at == at) & (AuditReport.id < ident)))
    rows = list(db.scalars(query))
    more = len(rows) > limit
    rows = rows[:limit]
    next_cursor = None
    if more and rows:
        last = rows[-1]
        next_cursor = "%d.%s" % (int(last.lead_at.timestamp() * 1_000_000), last.id)
    mails = {m.report_id: m for m in db.scalars(select(AuditMail).where(AuditMail.report_id.in_([r.id for r in rows])))}
    return {"items": [lead_view(r, mails.get(r.id)) for r in rows], "next_before": next_cursor}


def counts(db: Session, *, scope=None) -> dict:
    out = {s: 0 for s in STATUSES}
    query = select(AuditReport.lead_status, func.count()).where(AuditReport.lead_at.is_not(None))
    if scope is not None:
        query = query.where(AuditReport.id.in_(scope))
    for status, n in db.execute(query.group_by(AuditReport.lead_status)):
        out[status] = n
    out["total"] = sum(out[s] for s in STATUSES)
    return out


def _locked(db: Session, report_id) -> AuditReport:
    row = db.scalar(select(AuditReport).where(AuditReport.id == report_id).with_for_update()
                    .execution_options(populate_existing=True))
    if row is None or row.lead_at is None:
        raise LeadError("not_found", 404)
    return row


def active_lead(db: Session, report_id) -> AuditReport:
    """Блокировка до записи в журнал защищает от одновременного отзыва.
    Не ждем суточной очистки, если срок уже вышел. Удалять по отзыву можно и после срока.
    Выключение сбора новых заявок не отменяет согласие, данное по этой заявке.
    """
    row = _locked(db, report_id)
    if (row.lead_at + timedelta(days=RETENTION_DAYS) <= now()
            or not row.contact_enc or not row.consent_version or row.consent_version == "off"):
        raise LeadError("not_found", 404)
    return row


def telegram_allowed(version: str | None) -> bool:
    """Согласие с этой даты называет и имя в Telegram, и цель: связаться и передать отчет. Прежние версии цели не имели."""
    return TELEGRAM_SINCE <= (version or "") < "3"  # версия это дата ГГГГ-ММ-ДД, служебные слова сюда не попадают


def workable(row: AuditReport) -> bool:
    """По заявке ведут переговоры. Старые контакты Telegram с сайта собирали без этой цели, их не расширяем."""
    return row.contact_kind == "phone" or row.consent_version == MANUAL or telegram_allowed(row.consent_version)


def lead_for_action(db: Session, report_id, expected_lead_at: str | None, *, active: bool = True) -> AuditReport:
    """Время из списка связывает действие сотрудника с тем контактом, который он выбрал."""
    row = active_lead(db, report_id) if active else _locked(db, report_id)
    if expected_lead_at != row.lead_at.isoformat():
        raise LeadError("lead_changed", 409)
    return row


def reveal(db: Session, actor: AppUser, report_id, *, expected_lead_at: str | None) -> dict:
    """Контакт целиком, только по явному действию менеджера. Каждый показ пишется в журнал (без значения)."""
    row = lead_for_action(db, report_id, expected_lead_at)
    try:
        value = crypto.decrypt(row.contact_enc, row.id, "audit", "contact")
        item = lead_mail.of(db, row.id)
        email = lead_mail.address_of(item) if item is not None else None
    except crypto.KeyUnavailable:
        db.rollback()
        raise LeadError("key_unavailable", 503) from None
    except crypto.CryptoError:
        db.rollback()
        raise LeadError("contact_unreadable", 409) from None
    _log(db, actor, "audit_lead.reveal", row.id, kind=row.contact_kind)
    db.commit()
    return {"id": str(row.id), "kind": row.contact_kind, "value": value, "email": email}


_ORDER = {"new": 0, "in_work": 1, "done": 2}


def set_status(db: Session, actor: AppUser, report_id, status: str | None, *, expected_lead_at: str | None) -> dict:
    """new -> in_work -> done, назад не возвращается (заявку со статусом new посетитель еще может заменить)."""
    row = lead_for_action(db, report_id, expected_lead_at)
    if status not in ("in_work", "done"):
        raise LeadError("bad_status", 422)
    if _ORDER[status] <= _ORDER[row.lead_status or "new"]:
        raise LeadError("bad_transition", 409)
    before = row.lead_status
    row.lead_status = status
    from echo_api import sales

    sales.stage_changed(db, actor, row)
    _log(db, actor, "audit_lead.status", row.id, before=before, after=status)
    db.commit()
    return lead_view(row, lead_mail.of(db, row.id))


# ---------------------------------------------------------------- удаление

def working_days_since(received: date, today: date) -> int:
    """Рабочие дни (пн-пт) после даты получения до сегодня включительно. Праздники не учитываются: счет с запасом
    не в пользу оператора, окончательный срок сверяют вручную."""
    days = 0
    cur = received
    while cur < today:
        cur += timedelta(days=1)
        if cur.weekday() < 5:
            days += 1
    return days


def _received(received_on: date | None) -> tuple[date, int]:
    today = datetime.now(UTC).date()
    day = received_on or today
    if day > today or day < today - timedelta(days=RETENTION_DAYS + 31):
        raise LeadError("bad_date", 422)
    return day, working_days_since(day, today)


def _erase_row(db: Session, row: AuditReport) -> str:
    """Отчет без клиента удаляется целиком, привязанный теряет только заявку. Возвращает 'deleted' или 'wiped'."""
    if row.client_id is None:
        db.execute(delete(AuditReport).where(AuditReport.id == row.id))
        return "deleted"
    row.contact_kind = row.contact_enc = row.consent_version = row.lead_at = row.lead_status = row.page = None
    row.is_test = False
    return "wiped"


def erase(db: Session, actor: AppUser, report_id, reason: str, received_on: date | None, *,
          expected_lead_at: str | None) -> dict:
    row = lead_for_action(db, report_id, expected_lead_at, active=False)
    if reason not in ERASE_REASONS:
        raise LeadError("bad_reason", 422)
    day, worked = _received(received_on)
    rid = row.id
    how = _erase_row(db, row)
    _log(db, actor, "audit_lead.erase", rid, reason=reason, how=how, received_on=day.isoformat(),
         working_days=worked, overdue=worked > REVOKE_WORKING_DAYS)
    db.commit()
    return {"erased": 1, "how": how, "working_days": worked, "overdue": worked > REVOKE_WORKING_DAYS}


def _contacts(kind: str):
    """(id отчета, зашифрованное значение, id, к которому привязан шифр) заявок с контактом этого вида."""
    if kind == "email":
        return select(AuditReport.id, AuditMail.email_enc, AuditMail.id).join(
            AuditMail, AuditMail.report_id == AuditReport.id)
    return select(AuditReport.id, AuditReport.contact_enc, AuditReport.id).where(
        AuditReport.contact_enc.is_not(None), AuditReport.contact_kind == kind)


def erase_by_contact(db: Session, actor: AppUser, kind: str, value: str, received_on: date | None) -> dict:
    """Удалить все заявки человека по его контакту или почте (он пишет менеджеру или боту, а не знает ключ отчета).
    Просмотр с расшифровкой: заявок немного (срок хранения 365 дней). Нечитаемые ключом заявки пропускаются и
    считаются отдельно: менеджер видит, что часть не проверена, и удаляет их по одной из списка."""
    from echo_api import audit_service  # локально: audit_service вызывает этот модуль из очистки

    if kind == "email":
        wanted = normalize_email(value)
    else:
        try:
            wanted = audit_service.normalize_contact(kind, value)
        except audit_service.AuditError:
            wanted = None
    if wanted is None:
        raise LeadError("bad_contact", 422)
    day, worked = _received(received_on)
    field = "email" if kind == "email" else "contact"
    found = unreadable = scanned = 0
    last = None
    matched: list = []
    incomplete = False
    while True:  # просмотр пачками по id без блокировок: поиск не держит строки и не мешает посетителям
        q = _contacts(kind).order_by(AuditReport.id).limit(SCAN_BATCH)
        if last is not None:
            q = q.where(AuditReport.id > last)
        # отзыв согласия действует и на заявку скрытого проекта: иначе контакт остался бы, а ответ был бы об успехе
        batch = db.execute(q, execution_options=hidden_projects.SEE).all()
        if not batch:
            break
        for rid, enc, bound in batch:
            last = rid
            scanned += 1
            try:
                # имя в Telegram без учета регистра: @Ivan_Seo и @ivan_seo один человек
                if crypto.decrypt(enc, bound, "audit", field).casefold() == wanted.casefold():
                    matched.append(rid)
            except crypto.KeyUnavailable:
                db.rollback()
                raise LeadError("key_unavailable", 503) from None
            except crypto.CryptoError:
                unreadable += 1
        if scanned >= SCAN_LIMIT:
            incomplete = True  # не молчим: менеджер увидит предупреждение и повторит поиск или удалит заявки из списка
            break
    for rid in matched:  # удаление под блокировкой строки с повторной сверкой: заявку могли заменить за время просмотра
        row = db.scalar(select(AuditReport).where(AuditReport.id == rid).with_for_update()
                        .execution_options(populate_existing=True, **hidden_projects.SEE))
        found_now = db.execute(_contacts(kind).where(AuditReport.id == rid), execution_options=hidden_projects.SEE).first()
        if row is None or found_now is None:
            continue
        try:
            same = crypto.decrypt(found_now[1], found_now[2], "audit", field).casefold() == wanted.casefold()
        except crypto.CryptoError:
            same = False
        if same:
            _erase_row(db, row)
            found += 1
    _log(db, actor, "audit_lead.erase_by_contact", "", reason="revocation", kind=kind, count=found,
         unreadable=unreadable, scanned=scanned, incomplete=incomplete, received_on=day.isoformat(),
         working_days=worked, overdue=worked > REVOKE_WORKING_DAYS)
    db.commit()
    return {"erased": found, "unreadable": unreadable, "scanned": scanned, "incomplete": incomplete,
            "working_days": worked, "overdue": worked > REVOKE_WORKING_DAYS}


# ---------------------------------------------------------------- версия согласия

def consent_state(db: Session, settings: Settings) -> dict:
    """Что включено сейчас и чего не хватает для включения. Версию читает audit_service.consent_version по тем же
    правилам: только настройка из админки (окружение сбор не включает), `off` и неверное значение выключают сбор."""
    row = db.get(PlatformSetting, CONSENT_SETTING)
    setting = row.value.strip() if row is not None else None
    raw = setting or ""
    enabled = bool(raw) and raw.lower() != "off" and len(raw) <= 32 and "|" not in raw
    try:
        crypto._key()
        key_ready = True
    except crypto.KeyUnavailable:
        key_ready = False
    at = last_beat(db)
    return {
        "enabled": enabled,
        "version": raw if enabled else None,
        "source": "setting" if setting is not None else "none",
        "env_ignored": bool((settings.audit_consent_version or "").strip()),  # переменная окружения задана, но не действует
        "key_ready": key_ready,
        "retention_days": RETENTION_DAYS,
        "retention_last_run": at.isoformat() if at else None,
        "retention_fresh": retention_fresh(db),
        "checklist": [{"key": k, "text": t} for k, t in CHECKLIST],
        "counts": counts(db),
        "updated_at": row.updated_at.isoformat() if row is not None else None,
    }


def _upsert_setting(db: Session, actor: AppUser, value: str) -> None:
    stmt = insert(PlatformSetting).values(key=CONSENT_SETTING, value=value, updated_by=actor.id, updated_at=now())
    db.execute(stmt.on_conflict_do_update(index_elements=["key"], set_={
        "value": stmt.excluded.value, "updated_by": stmt.excluded.updated_by, "updated_at": stmt.excluded.updated_at}))


def set_consent(db: Session, actor: AppUser, settings: Settings, version: str, confirmed: list[str]) -> dict:
    """Включить сбор контактов для версии согласия. Условия проверяет сервер там, где может (ключ шифрования,
    работа очистки), остальное подтверждает суперадмин по списку; подтвержденные пункты пишутся в журнал."""
    version = (version or "").strip()
    if not VERSION_RE.match(version):
        raise LeadError("bad_version", 422)
    try:
        datetime.strptime(version, "%Y-%m-%d")
    except ValueError:
        raise LeadError("bad_version", 422) from None
    if not consent_state(db, settings)["key_ready"]:
        raise LeadError("key_unavailable", 409)
    if not retention_fresh(db):
        raise LeadError("retention_not_running", 409)
    if sorted(set(confirmed)) != sorted(CHECKLIST_KEYS):
        raise LeadError("checklist_incomplete", 422)
    before = consent_state(db, settings)
    _upsert_setting(db, actor, version)
    _log(db, actor, "audit_consent.set", CONSENT_SETTING, version=version, previous=before["version"],
         previous_source=before["source"], confirmed=list(CHECKLIST_KEYS))
    db.commit()
    return consent_state(db, settings)


def disable_consent(db: Session, actor: AppUser, settings: Settings) -> dict:
    """Выключить сбор контактов сразу (без условий). Уже собранные заявки остаются и живут по сроку хранения."""
    before = consent_state(db, settings)
    _upsert_setting(db, actor, "off")
    _log(db, actor, "audit_consent.off", CONSENT_SETTING, previous=before["version"], previous_source=before["source"])
    db.commit()
    return consent_state(db, settings)


def expired_count(db: Session) -> int:
    """Сколько заявок старше срока хранения лежит сейчас (после очистки должно быть 0)."""
    cutoff = func.now() - text("interval '%d days'" % RETENTION_DAYS)
    return db.scalar(select(func.count()).select_from(AuditReport)
                     .where(AuditReport.lead_at.is_not(None), AuditReport.lead_at < cutoff)) or 0

