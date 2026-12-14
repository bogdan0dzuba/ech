"""Финансы компании (/api/admin/finance, раздел «finance»; docs/ADMIN.md разделы 3, 4, 5; Issues #67, #68).

Счета и загрузка выписок CSV: файл -> предпросмотр -> подтверждение одной транзакцией или отмена. Нет данных: пустые
списки и null, а не ноль. Содержимое выписок (ПДн плательщиков) в журнал не пишется: только id, число строк, статус."""
import uuid
from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, StrictInt, StrictStr
from sqlalchemy import String, cast, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from echo_api import access
from echo_api.admin_routes import Admin, fresh_until, require_admin, require_section
from echo_api.database import get_db
from echo_api.finance import finance_db, importer
from echo_api.finance.models import FinAccount, FinImport, FinTransaction
from echo_api.models import now

router = APIRouter(prefix="/api/admin", dependencies=[Depends(require_admin)])
require_finance = require_section("finance")


def require_finance_fresh(admin: Admin = Depends(require_finance)) -> Admin:
    """Загрузка и подтверждение выписки: свежий код TOTP не старше 10 минут (ADMIN.md, правило 5; приемка PR 325)."""
    if fresh_until(admin.session) is None:
        raise HTTPException(403, "reauth_required")
    return admin


def _uuid(value: str) -> uuid.UUID:
    try:
        return uuid.UUID(value)
    except ValueError:
        raise HTTPException(404, "not_found") from None


def _safe_text(value: str) -> str:
    """Пробелы схлопнуты, управляющие символы (в том числе NUL) и суррогаты убраны: иначе запись в базу падает (500)."""
    cleaned = "".join(ch for ch in value if ch.isprintable() or ch.isspace())
    cleaned = cleaned.encode("utf-8", "ignore").decode("utf-8")
    return " ".join(cleaned.split())


def _account_view(a: FinAccount) -> dict:
    return {"id": str(a.id), "name": a.name, "kind": a.kind, "currency": a.currency, "is_active": a.is_active,
            "opening_date": a.opening_date.isoformat() if a.opening_date else None,
            "opening_balance_minor": a.opening_balance_minor if a.opening_date else None}


@router.get("/finance")
def overview(admin: Admin = Depends(require_finance), db: Session = Depends(get_db)):
    return {"accounts": [_account_view(a) for a in finance_db.accounts(db)]}


class AccountIn(BaseModel):
    name: StrictStr
    kind: StrictStr
    currency: StrictStr = "RUB"
    opening_balance_minor: StrictInt = 0
    opening_date: StrictStr | None = None


@router.post("/finance/accounts", status_code=201)
def create_account(body: AccountIn, admin: Admin = Depends(require_finance), db: Session = Depends(get_db)):
    name = _safe_text(body.name)
    if not name or len(name) > 200:
        raise HTTPException(400, "bad_name")
    if body.kind not in ("bank", "cash", "payment_system"):
        raise HTTPException(400, "bad_kind")
    if not importer._CURRENCY.fullmatch(body.currency):
        raise HTTPException(400, "bad_currency")
    if abs(body.opening_balance_minor) >= 2**62:
        raise HTTPException(400, "bad_balance")
    opened = None
    if body.opening_date is not None:
        try:
            opened = date.fromisoformat(body.opening_date)
        except ValueError:
            raise HTTPException(400, "bad_date") from None
    acc = FinAccount(name=name, kind=body.kind, currency=body.currency,
                     opening_balance_minor=body.opening_balance_minor, opening_date=opened)
    db.add(acc)
    db.flush()
    access.audit(db, admin.user, "finance.account_create", acc.id)
    db.commit()
    return _account_view(acc)


@router.get("/finance/template")
def template(admin: Admin = Depends(require_finance)):
    return Response(importer.TEMPLATE_CSV, media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": 'attachment; filename="echo-statement-template.csv"'})


def _import_view(imp: FinImport, extra: dict | None = None) -> dict:
    view = {"id": str(imp.id), "account_id": str(imp.account_id), "filename": imp.filename, "status": imp.status,
            "uploaded_at": imp.uploaded_at.isoformat(),
            "period_from": imp.period_from.isoformat() if imp.period_from else None,
            "period_to": imp.period_to.isoformat() if imp.period_to else None,
            "rows_total": imp.rows_total, "rows_new": imp.rows_new, "rows_duplicate": imp.rows_duplicate,
            "rows_error": imp.rows_error}
    view.update(extra or {})
    return view


def _existing_keys(db: Session, account_id, keys: list[str]) -> set[str]:
    if not keys:
        return set()
    return set(db.scalars(select(FinTransaction.dedup_key).where(
        FinTransaction.account_id == account_id, FinTransaction.deleted_at.is_(None),
        FinTransaction.dedup_key.in_(keys))))


def _preview(parsed: importer.Parsed, fresh: set[str]) -> dict:
    new = [r for r in parsed.rows if r.dedup_key in fresh]
    return {"income_minor": sum(r.amount_minor for r in new if r.direction == "in"),
            "expense_minor": sum(r.amount_minor for r in new if r.direction == "out"),
            "errors": parsed.errors[:50]}  # без содержимого строк: только номер и код


@router.post("/finance/imports", status_code=201)
async def upload(request: Request, account_id: str, filename: str = "statement.csv",
                 admin: Admin = Depends(require_finance_fresh), db: Session = Depends(get_db)):
    """Тело запроса: сам файл CSV (до 10 МБ). Ответ: предпросмотр, запись в базу только после подтверждения."""
    acc = db.get(FinAccount, _uuid(account_id))
    if acc is None:
        raise HTTPException(404, "not_found")
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > importer.MAX_BYTES:
        raise HTTPException(413, "too_large")
    data = await request.body()
    digest = importer.sha256_hex(data)
    if len(data) > importer.MAX_BYTES:
        raise HTTPException(413, "too_large")
    same = db.scalar(select(FinImport).where(FinImport.sha256 == digest, FinImport.status != "rejected"))
    if same is not None:
        return JSONResponse({"error": "duplicate_file", "import_id": str(same.id)}, status_code=409)
    try:
        parsed = importer.parse_csv(data)
    except importer.ImportRefused as refused:
        raise HTTPException(422, refused.code) from None
    existing = _existing_keys(db, acc.id, [r.dedup_key for r in parsed.rows])
    fresh = {r.dedup_key for r in parsed.rows} - existing
    imp = FinImport(account_id=acc.id, uploaded_by=admin.user.id, filename=_safe_text(filename)[:300] or "file",
                    sha256=digest, format_profile="template", period_from=parsed.period_from,
                    period_to=parsed.period_to, rows_total=parsed.total, rows_new=len(fresh),
                    rows_duplicate=len(parsed.rows) - len(fresh), rows_error=len(parsed.errors), status="parsed",
                    source="file", stored_path=importer.store_file(data, digest))
    db.add(imp)
    try:
        db.flush()
    except IntegrityError:  # параллельная загрузка того же файла
        db.rollback()
        raise HTTPException(409, "duplicate_file") from None
    access.audit(db, admin.user, "finance.import_upload", imp.id, rows=parsed.total, errors=len(parsed.errors))
    db.commit()
    return _import_view(imp, _preview(parsed, fresh))


@router.get("/finance/imports")
def list_imports(admin: Admin = Depends(require_finance), db: Session = Depends(get_db)):
    rows = db.scalars(select(FinImport).order_by(FinImport.uploaded_at.desc()).limit(200)).all()
    return {"items": [_import_view(i) for i in rows]}


def _lock_account(db: Session, account_id) -> None:
    """Подтверждение и отмена на одном счете идут по очереди: иначе строки могут потеряться."""
    db.execute(select(FinAccount.id).where(FinAccount.id == account_id).with_for_update())


def _load(db: Session, import_id: str) -> FinImport:
    imp = db.scalar(select(FinImport).where(FinImport.id == _uuid(import_id)).with_for_update())
    if imp is None:
        raise HTTPException(404, "not_found")
    return imp


@router.post("/finance/imports/{import_id}/confirm")
def confirm(import_id: str, admin: Admin = Depends(require_finance_fresh), db: Session = Depends(get_db)):
    """Записывает новые операции одной транзакцией; повторные строки пропускаются (rows_duplicate)."""
    imp = _load(db, import_id)
    if imp.status != "parsed":
        raise HTTPException(409, "not_parsed")
    try:
        with open(imp.stored_path, "rb") as f:
            data = f.read()
    except OSError:
        raise HTTPException(409, "file_missing") from None
    if importer.sha256_hex(data) != imp.sha256:
        raise HTTPException(409, "file_changed")
    _lock_account(db, imp.account_id)
    parsed = importer.parse_csv(data)
    existing = _existing_keys(db, imp.account_id, [r.dedup_key for r in parsed.rows])
    fresh = {r.dedup_key for r in parsed.rows} - existing
    db.add_all(importer.transactions(imp.account_id, imp.id, parsed, fresh))
    imp.rows_new, imp.rows_duplicate = len(fresh), len(parsed.rows) - len(fresh)
    imp.status = "confirmed"
    access.audit(db, admin.user, "finance.import_confirm", imp.id, rows_new=imp.rows_new,
                 rows_duplicate=imp.rows_duplicate)
    try:
        db.commit()
    except IntegrityError:  # те же строки записал параллельный импорт: ничего не пишем
        db.rollback()
        raise HTTPException(409, "conflict") from None
    return _import_view(imp)


@router.post("/finance/imports/{import_id}/reject")
def reject(import_id: str, admin: Admin = Depends(require_finance), db: Session = Depends(get_db)):
    """Отмена импорта целиком: операции помечаются удаленными, ключи освобождаются (файл можно загрузить снова)."""
    imp = _load(db, import_id)
    if imp.status == "rejected":
        raise HTTPException(409, "already_rejected")
    _lock_account(db, imp.account_id)
    if imp.status == "confirmed":
        other = db.scalar(select(FinImport.id).where(
            FinImport.account_id == imp.account_id, FinImport.status == "confirmed", FinImport.id != imp.id,
            FinImport.rows_duplicate > 0).limit(1))
        if other is not None:  # строки того импорта могли быть пропущены как повторы этого (порядок не важен)
            return JSONResponse({"error": "later_import_overlaps", "import_id": str(other)}, status_code=409)
    removed = db.execute(update(FinTransaction).where(
        FinTransaction.import_id == imp.id, FinTransaction.deleted_at.is_(None)).values(
            deleted_at=now(), dedup_key=func.concat("del:", cast(FinTransaction.id, String)))).rowcount
    # ключи освобождаются: исправленный файл можно загрузить снова (уникальность полная, миграции расширяющие)
    imp.sha256 = "rejected:" + imp.id.hex
    imp.status = "rejected"
    access.audit(db, admin.user, "finance.import_reject", imp.id, rows_removed=removed)
    db.commit()
    return _import_view(imp)
