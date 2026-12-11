"""Финансы компании (/api/admin/finance, раздел «finance»; docs/ADMIN.md разделы 3, 4, 6; Issue #67).

Пока только чтение списка счетов: импорт выписок, ДДС и операции появятся следующими задачами (#68, #69).
Нет счетов: пустой список, «Нет данных» на экране, а не ноль. Данные компании клиенту недоступны."""
from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from echo_api.admin_routes import Admin, require_admin, require_section
from echo_api.database import get_db
from echo_api.finance import finance_db

router = APIRouter(prefix="/api/admin", dependencies=[Depends(require_admin)])
require_finance = require_section("finance")


@router.get("/finance")
def overview(admin: Admin = Depends(require_finance), db: Session = Depends(get_db)):
    return {
        "accounts": [
            {"id": str(a.id), "name": a.name, "kind": a.kind, "currency": a.currency, "is_active": a.is_active,
             "opening_date": a.opening_date.isoformat() if a.opening_date else None,
             "opening_balance_minor": a.opening_balance_minor if a.opening_date else None}
            for a in finance_db.accounts(db)
        ],
    }
