"""Коммерческие предложения в разделе заявок аудита."""

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from echo_api import proposals, sales
from echo_api.admin_leads_routes import _id, fail, reply, require_leads
from echo_api.admin_routes import Admin, fresh_until, require_admin
from echo_api.audit_leads import LeadError
from echo_api.database import get_db

router = APIRouter(prefix="/api/admin/audit-leads", dependencies=[Depends(require_admin)])


@router.get("/{report_id}/proposals")
def list_versions(report_id: str, admin: Admin = Depends(require_leads), db: Session = Depends(get_db)):
    try:
        return reply(proposals.list_versions(db, _id(report_id), sales.enabled()))
    except LeadError as exc:
        return fail(exc)


@router.post("/{report_id}/proposals")
def create_version(
    report_id: str, content: proposals.ProposalContent,
    admin: Admin = Depends(require_leads), db: Session = Depends(get_db),
):
    try:
        return reply(proposals.create_version(db, admin.user, _id(report_id), content, sales.enabled()), 201)
    except LeadError as exc:
        return fail(exc)


def require_leads_fresh(admin: Admin = Depends(require_leads)) -> Admin:
    """Утверждение условий и цены требует того же свежего входа, что и запись платежа."""
    if fresh_until(admin.session) is None:
        raise HTTPException(403, "reauth_required")
    return admin


@router.post("/{report_id}/proposals/{proposal_id}/approve")
def approve_version(
    report_id: str, proposal_id: str, admin: Admin = Depends(require_leads_fresh),
    db: Session = Depends(get_db),
):
    try:
        return reply(proposals.approve_version(db, admin.user, _id(report_id), _id(proposal_id), sales.enabled()))
    except LeadError as exc:
        return fail(exc)
