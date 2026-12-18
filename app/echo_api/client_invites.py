"""Приглашение клиента из раздела «Клиенты» админки (поручение владельца 18.12.2026, пункт 4; миграция 0083).

Приглашение это строка access_grant вида client_invite: допуск к регистрации ровно одному адресу при любом режиме
регистрации (access.signup_allowed), срок TTL. Владение адресом человек доказывает кодом входа на этот адрес (или
входом через Яндекс ID с этой почтой на домене Яндекса), поэтому ссылка в письме доступа не дает и токена в ней нет.

Правила:
- приглашают только новый адрес: аккаунт с этим ключом уже есть -> already_registered (не дублируем и не объединяем);
- одно действующее приглашение на адрес (already_invited); истекшее можно отправить заново (срок продлевается);
- при регистрации (access.apply_on_login, created) название компании становится названием клиента, тариф назначается
  пакетом с сегодняшней даты по Москве; сайт только для админа: адрес сайта клиент вводит сам (там проверка и
  первая диагностика, put_site);
- вход уже существующего человека с ключом приглашения гасит приглашение, но его клиента не меняет;
- отмена удаляет строку (как у приглашения админа), след остается в журнале платформы без адресов.
Этапы после регистрации («Добавил сайт», «Подключает аналитику»...) считает модуль списка клиентов, не этот.
"""
import re
import uuid
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from echo_api import access, mail
from echo_api.models import AccessGrant, AppUser, Client, Membership, ServicePlan, now

KIND = "client_invite"
TTL = timedelta(days=14)
COMPANY_MAX = 200
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_LINKISH = re.compile(r"://|www\.|@", re.IGNORECASE)


class InviteError(Exception):
    def __init__(self, code: str, status: int = 400):
        super().__init__(code)
        self.code, self.status = code, status


def _uuid(value) -> uuid.UUID:
    try:
        return uuid.UUID(str(value))
    except ValueError:
        raise InviteError("not_found", 404) from None


def clean_email(raw) -> tuple[str, str]:
    """(адрес в нижнем регистре, ключ человека). Только адрес почты: логин Яндекса без почты письма не получит."""
    email = (raw or "").strip().lower() if isinstance(raw, str) else ""
    identity = access.identity_of(email) if "@" in email else None
    if identity is None or not mail.valid_address(email):
        raise InviteError("invalid_email")
    return email, identity


def clean_company(raw) -> str | None:
    if raw is None:
        return None
    value = " ".join(str(raw).split())
    if _CONTROL.search(value) or len(value) > COMPANY_MAX or _LINKISH.search(value):
        raise InviteError("invalid_company")  # название уходит в письмо на чужой адрес: без ссылок и адресов
    return value or None


def clean_site(raw) -> str | None:
    if raw is None or not str(raw).strip():
        return None
    from echo_api.api_routes import normalize_site_url  # то же правило адреса, что у клиента (punycode, без IP)
    try:
        return normalize_site_url(str(raw))
    except ValueError:
        raise InviteError("invalid_site") from None


def clean_plan(db: Session, raw) -> ServicePlan | None:
    if raw is None or raw == "":
        return None
    try:
        pid = uuid.UUID(str(raw))
    except ValueError:
        raise InviteError("plan_not_found", 404) from None
    plan = db.get(ServicePlan, pid)
    if plan is None:
        raise InviteError("plan_not_found", 404)
    if not plan.active:
        raise InviteError("plan_inactive", 409)
    return plan


def status_of(grant: AccessGrant) -> str:
    if grant.used_at is not None:
        return "registered"
    if grant.expires_at is not None and grant.expires_at <= now():
        return "expired"
    return "invited"


def create(db: Session, actor: AppUser, *, email: str, identity: str, company: str | None, site_url: str | None,
           plan: ServicePlan | None) -> AccessGrant:
    """Создать приглашение, не фиксируя транзакцию. Ключ человека блокируется через строки app_user и строку
    приглашения, поэтому два одновременных приглашения одного адреса дают одно (уникальный ключ kind + identity)."""
    if access.users_by_identity(db, identity, lock=True):
        raise InviteError("already_registered", 409)
    old = db.scalar(select(AccessGrant).where(AccessGrant.kind == KIND, AccessGrant.identity == identity)
                    .with_for_update())
    if old is not None:
        if old.used_at is None and old.expires_at > now():
            raise InviteError("already_invited", 409)
        db.delete(old)  # истекшее или использованное (аккаунт с тех пор удален): начинаем заново
        db.flush()
    grant = AccessGrant(kind=KIND, identity=identity, label=email, created_by=actor.id, expires_at=now() + TTL,
                        company=company, site_url=site_url, plan_id=plan.id if plan else None, mail_count=0)
    db.add(grant)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise InviteError("already_invited", 409) from None
    access.audit(db, actor, "client.invite", grant.id, company=company is not None, site=site_url is not None,
                 plan=plan is not None)
    return grant


def get(db: Session, invite_id, lock: bool = False) -> AccessGrant:
    query = select(AccessGrant).where(AccessGrant.id == _uuid(invite_id), AccessGrant.kind == KIND)
    grant = db.scalar(query.with_for_update() if lock else query)
    if grant is None:
        raise InviteError("not_found", 404)
    return grant


def prepare_resend(db: Session, actor: AppUser, invite_id) -> AccessGrant:
    """Повторная отправка: только неиспользованное приглашение. Пауза и предел на одно приглашение проверяются
    здесь, общий предел в час в client_invite_mail.reserve. Срок продлевается там же и только при попытке письма:
    при выключенной почте или пределе в час повтор срок не меняет (иначе продление без предела и паузы)."""
    from echo_api import client_invite_mail as cim

    grant = get(db, invite_id, lock=True)
    if grant.used_at is not None:
        raise InviteError("already_registered", 409)
    if access.users_by_identity(db, grant.identity):
        raise InviteError("already_registered", 409)  # зарегистрировался мимо приглашения (другой способ входа)
    if (grant.mail_count or 0) >= cim.MAX_PER_INVITE:
        raise InviteError("resend_limit", 409)
    if cim.resend_after(grant) is not None:
        raise InviteError("resend_too_soon", 429)
    access.audit(db, actor, "client.invite_resend", grant.id)
    return grant


def cancel(db: Session, actor: AppUser, invite_id) -> None:
    grant = get(db, invite_id, lock=True)
    if grant.used_at is not None:
        raise InviteError("already_registered", 409)
    db.delete(grant)
    access.audit(db, actor, "client.invite_cancel", grant.id)


def owner_clients(db: Session, user_ids) -> dict:
    """Клиент, созданный при регистрации: первый по дате клиент, где человек владелец."""
    out: dict = {}
    if not user_ids:
        return out
    rows = db.execute(select(Membership.user_id, Client.id, Client.name)
                      .join(Client, Client.id == Membership.client_id)
                      .where(Membership.user_id.in_(list(user_ids)), Membership.role == "owner")
                      .order_by(Client.created_at, Client.id))
    for uid, cid, name in rows:
        out.setdefault(uid, (cid, name))
    return out


def listing(db: Session, limit: int = 200) -> list[AccessGrant]:
    """Сначала действующие и истекшие (их ведет админ), затем зарегистрированные; новые выше."""
    return list(db.scalars(select(AccessGrant).where(AccessGrant.kind == KIND)
                           .order_by(AccessGrant.used_at.is_not(None), AccessGrant.created_at.desc(), AccessGrant.id)
                           .limit(limit)))


def apply_on_signup(db: Session, user: AppUser, keys: set, created: bool) -> int:
    """Из access.apply_on_login, до commit входа. Погасить действующие приглашения клиента на ключи человека; если
    аккаунт создан этим входом, перенести в его клиента название компании и тариф. Вернуть число погашенных."""
    if not keys:
        return 0
    grants = list(db.scalars(access._active(select(AccessGrant).where(
        AccessGrant.kind == KIND, AccessGrant.identity.in_(keys))).order_by(AccessGrant.created_at)
        .with_for_update()))
    if not grants:
        return 0
    current = now()
    client_id = None
    if created:
        owned = owner_clients(db, [user.id]).get(user.id)
        client_id = owned[0] if owned else None
    applied = False
    for grant in grants:
        grant.used_at, grant.used_by = current, user.id
        detail = {"created": created, "company": False, "plan": None}
        if client_id is not None and not applied:
            applied = True  # несколько приглашений на ключи одного человека: применяется самое раннее
            if grant.company:
                db.get(Client, client_id).name = grant.company
                detail["company"] = True
            if grant.plan_id is not None:
                detail["plan"] = _assign_plan(db, client_id, grant.plan_id)
        access.audit(db, None, "client.invite_used", grant.id, client_id=str(client_id) if client_id else None,
                     **detail)
    return len(grants)


def _assign_plan(db: Session, client_id, plan_id) -> str:
    """Тариф из приглашения: пакет с сегодняшнего дня по Москве. Отказ (тариф стал неактивным) регистрацию не
    отменяет: вход важнее, тариф назначит админ; код отказа идет в журнал."""
    from echo_api import service_package as sp

    try:
        with db.begin_nested():
            sp.assign(db, client_id, None, plan_id, sp.today())
    except sp.PackageError as e:
        return e.code
    return "assigned"
