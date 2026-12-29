"""Вход клиента в кабинет, который завел сотрудник (Issue #1671, шаг 2).

Сайт и дальше ведет сотрудник: он остается владельцем проекта. Клиент получает членство `member`, так что адреса,
данные и история кабинета прежние. Новых столбцов нет: место клиента это участник с обычным аккаунтом
(`platform_role = client`) в проекте, которым владеет сотрудник. На проект одно место.

Что меняется после первого входа клиента:
- статьи согласует он, у сотрудника этой кнопки больше нет;
- разрешить Echo AI менять свой сайт может только он. Прежние разрешения действуют, выключить их могут оба.
До входа все это делает сотрудник. Закрыли вход: права возвращаются сотруднику, а разрешения клиента больше не
действуют, потому что давшего их человека в проекте нет.

Приглашение это обычная строка `access_grant` вида client_invite, связанная с проектом сразу. От приглашения к
оплаченной карточке ее отличает владелец: у карточки его еще нет. Ссылка в письме доступа не дает, адрес человек
подтверждает входом. Оплата не нужна: место не создает проекта, а работу по сайту открывает его тариф.
"""
from urllib.parse import urlsplit

from sqlalchemy import and_, select
from sqlalchemy.orm import Session, aliased

from echo_api import access, domain_names
from echo_api import client_invites as ci
from echo_api.models import AccessGrant, AppUser, AuditLog, Client, DeletionRequest, Membership, Site, now

STAFF = ("admin", "super_admin")


def _led_by(*roles):
    owner, person = aliased(Membership), aliased(AppUser)
    return select(owner.user_id).join(person, person.id == owner.user_id).where(
        owner.client_id == Membership.client_id, owner.role == "owner", person.platform_role.in_(roles)).exists()


# участник кабинета, которым владеет сам клиент, места не занимает: он только читает (решение 890)
IS_SEAT = and_(Membership.role == "member", AppUser.platform_role == "client", _led_by(*STAFF), ~_led_by("client"))


# ---------- кто решает ----------

def joined(db: Session, client_id) -> tuple[Membership, AppUser] | None:
    """Клиент, который вошел в этот проект. Отключенный аккаунт решать не может, и ждать его незачем."""
    return db.execute(select(Membership, AppUser).join(AppUser, AppUser.id == Membership.user_id).where(
        Membership.client_id == client_id, IS_SEAT, AppUser.disabled_at.is_(None))
        .order_by(AppUser.created_at, AppUser.id).limit(1)).first()


def people(db: Session, client_ids) -> dict:
    """{проект: вошедшие клиенты} для сводки по многим сайтам. Правило то же, что в joined."""
    out: dict = {}
    for cid, uid in db.execute(select(Membership.client_id, Membership.user_id)
                               .join(AppUser, AppUser.id == Membership.user_id)
                               .where(Membership.client_id.in_(client_ids), IS_SEAT, AppUser.disabled_at.is_(None))):
        out.setdefault(cid, set()).add(uid)
    return out


def decides(db: Session, user: AppUser, role: str, client_id) -> bool:
    """Согласует ли этот человек статьи и дает ли разрешение менять сайт."""
    if role == "owner":
        return joined(db, client_id) is None
    return role == "member" and may_consent(db, client_id, user.id)


def may_consent(db: Session, client_id, user_id) -> bool:
    """Разрешение дал человек, который и сейчас вправе его давать: владелец проекта или вошедший клиент."""
    return db.scalar(select(Membership.user_id).join(AppUser, AppUser.id == Membership.user_id).where(
        Membership.client_id == client_id, Membership.user_id == user_id,
        (Membership.role == "owner") | and_(IS_SEAT, AppUser.disabled_at.is_(None)))) is not None


def suspended(db: Session, client_id, user_id) -> bool:
    """Разрешение дал вошедший клиент, а его аккаунт отключен: пока это так, разрешение не действует."""
    return db.scalar(select(Membership.user_id).join(AppUser, AppUser.id == Membership.user_id).where(
        Membership.client_id == client_id, Membership.user_id == user_id, IS_SEAT,
        AppUser.disabled_at.is_not(None))) is not None


# ---------- приглашение ----------

def owned(db: Session, client_id) -> bool:
    return db.scalar(select(Membership.user_id).where(
        Membership.client_id == client_id, Membership.role == "owner").limit(1)) is not None


def refusal(db: Session, client: Client | None) -> str | None:
    """Почему в этот проект нельзя пригласить клиента. Вызывающий держит строку клиента."""
    if client is None or client.internal or client.status == "deleted" or db.scalar(select(DeletionRequest.id).where(
            DeletionRequest.client_id == client.id, DeletionRequest.status.in_(("new", "approved"))).limit(1)):
        return "project_unavailable"
    roles = set(db.scalars(select(AppUser.platform_role).join(Membership, Membership.user_id == AppUser.id).where(
        Membership.client_id == client.id, Membership.role == "owner")))
    if not roles:
        return "project_unavailable"
    if "client" in roles:
        return "client_owns"
    return "already_joined" if joined(db, client.id) else None


def lock(db: Session, client_id) -> Client | None:
    return db.scalar(select(Client).where(Client.id == client_id).with_for_update()
                     .execution_options(populate_existing=True))


def _grants(client_id):
    return select(AccessGrant).where(AccessGrant.kind == ci.KIND, AccessGrant.invited_client_id == client_id,
                                     AccessGrant.used_at.is_(None))


def _account(db: Session, email: str, identity: str) -> AppUser | None:
    """Действующий аккаунт с этим адресом. Сотрудника клиентом не сделать: он и так видит кабинет."""
    users = access.users_by_identity(db, identity, lock=True)
    if any(u.platform_role in STAFF for u in users):
        raise ci.InviteError("staff_account", 409)
    active = [u for u in users if u.disabled_at is None]
    if users and not active:
        raise ci.InviteError("account_disabled", 409)
    # вход по почте и вход через Яндекс могут быть двумя аккаунтами одного человека: берем тот, где адрес тот же
    return min(active, key=lambda u: (u.email or "").lower() != email, default=None)


def invite(db: Session, actor: AppUser, client_id, raw_email, *, closed: bool) -> AccessGrant | None:
    """Открыть клиенту проект. Аккаунт с этим адресом уже есть: сайт появляется в нем сразу (None). Иначе приглашение.
    closed: регистрация закрыта для приглашений этого сотрудника. Без commit."""
    email, identity = ci.clean_email(raw_email)
    user = _account(db, email, identity)  # люди раньше карточки, как у обычного приглашения (Issue #1514)
    client = lock(db, client_id)
    error = refusal(db, client)
    if client is None or error:
        raise ci.InviteError(error or "project_unavailable", 409)
    if user is None and closed:
        raise ci.InviteError("signup_closed", 403)
    for old in db.scalars(_grants(client.id).with_for_update()):
        if old.expires_at > now():
            # место ждет другого человека: «этому адресу уже отправлено» было бы неправдой (старая вкладка)
            raise ci.InviteError("already_invited" if old.identity == identity else "seat_invited", 409)
        db.delete(old)
    db.flush()
    if user is not None:
        _seat(db, user, client.id)
        access.audit(db, actor, "client.login_opened", client.id, user_id=str(user.id))
        return None
    try:
        grant = ci.create(db, actor, email=email, identity=identity, company=client.name[:ci.COMPANY_MAX],
                          site_url=None, plan=None)
    except ci.InviteError as e:  # свое приглашение проверили выше: этот адрес ждут в другом проекте
        raise ci.InviteError("invited_elsewhere" if e.code == "already_invited" else e.code, e.status) from None
    grant.invited_client_id = client.id
    access.audit(db, actor, "client.invite_link", grant.id, client_id=str(client.id), seat=True)
    return grant


def is_seat(db: Session, grant: AccessGrant) -> bool:
    return grant.invited_client_id is not None and owned(db, grant.invited_client_id)


def check_resend(db: Session, grant: AccessGrant, *, closed: bool) -> None:
    """Перед повторным письмом: проект все еще ждет клиента. Строку клиента взял prepare_resend."""
    if error := refusal(db, db.get(Client, grant.invited_client_id)):
        raise ci.InviteError(error, 409)
    if closed:
        raise ci.InviteError("signup_closed", 403)


# ---------- вход ----------

def _seat(db: Session, user: AppUser, client_id) -> None:
    db.add(Membership(user_id=user.id, client_id=client_id, role="member"))
    db.add(AuditLog(client_id=client_id, actor_user_id=user.id, actor_role="client", action="client.joined",
                    object_id=str(client_id), detail={}))


def target(db: Session, grant: AccessGrant) -> Client | None:
    """Проект для первой регистрации по приглашению или None, если место уже недоступно."""
    client = lock(db, grant.invited_client_id)
    live = grant.expires_at is not None and grant.expires_at > now()
    return client if live and refusal(db, client) is None else None


def take(db: Session, user: AppUser, grant: AccessGrant, created: bool) -> bool:
    """Вход по приглашению: человек получает место в проекте. Строку клиента уже держит вызывающий."""
    cid = grant.invited_client_id
    # тот, кого зовут и в администраторы, получит кабинет как сотрудник
    if (user.platform_role != "client" or access.active_invites(db, access.keys_for(user))
            or refusal(db, db.get(Client, cid)) is not None):
        return False
    _seat(db, user, cid)
    grant.used_at, grant.used_by = now(), user.id
    access.audit(db, None, "client.invite_used", grant.id, client_id=str(cid), created=created, seat=True)
    return True


def close(db: Session, actor: AppUser, client_id, user_id) -> bool:
    """Закрыть клиенту вход в проект. Аккаунт человека и данные проекта остаются. user_id: кого видел сотрудник."""
    db.execute(select(AppUser.id).where(AppUser.id == user_id).with_for_update(key_share=True))
    lock(db, client_id)
    seat = db.scalar(select(Membership).join(AppUser, AppUser.id == Membership.user_id).where(
        Membership.client_id == client_id, Membership.user_id == user_id, IS_SEAT).with_for_update(of=Membership))
    if seat is None:
        return False
    db.delete(seat)
    db.flush()
    # они берут правила отсюда: импорт на месте, без цикла
    from echo_api import dzen_repo, page_edit, page_merge, site_edit

    site_edit.on_login_closed(db, client_id, user_id, actor.id)
    page_edit.on_login_closed(db, client_id, user_id, actor.id)
    page_merge.on_login_closed(db, client_id, user_id, actor.id)
    dzen_repo.on_login_closed(db, client_id, user_id, actor.id)
    access.audit(db, actor, "client.login_closed", client_id, user_id=str(user_id))
    db.add(AuditLog(client_id=client_id, actor_user_id=actor.id, actor_role="admin", action="client.login_closed",
                    object_id=str(client_id), detail={"user_id": str(user_id)}))
    return True


# ---------- карточка ----------

def state(db: Session, client: Client, actor: AppUser, settings) -> dict:
    """Вход клиента для карточки: own (клиент сам владелец), joined, invited, expired или none.
    signup_closed: письмо от этого сотрудника (у готового приглашения от того, кто звал) сейчас не откроет вход."""
    from echo_api import client_invite_mail as cim

    seat = db.execute(select(Membership, AppUser).join(AppUser, AppUser.id == Membership.user_id).where(
        Membership.client_id == client.id, IS_SEAT).order_by(AppUser.disabled_at.is_not(None), AppUser.created_at)
        .limit(1)).first()
    if seat is not None:
        row, user = seat
        return {"status": "joined", "user_id": str(user.id), "login": user.email or user.yandex_login,
                "disabled": user.disabled_at is not None,
                "last_activity_at": row.last_active_at.isoformat() if row.last_active_at else None}
    error = refusal(db, client)
    if error == "client_owns":
        return {"status": "own"}
    grant = db.scalar(_grants(client.id).order_by(AccessGrant.created_at.desc(), AccessGrant.id).limit(1))
    if error or grant is None:
        return {"status": "none", "can_invite": error is None, "signup_closed": ci.closed_for(db, actor, settings)}
    after = cim.resend_after(grant)
    closed = ci.closed_for(db, db.get(AppUser, grant.created_by) if grant.created_by else None, settings)
    return {"status": ci.status_of(grant), "can_invite": True, "invite_id": str(grant.id), "login": grant.label,
            "expires_at": grant.expires_at.isoformat(), "mail_status": grant.mail_status,
            "can_resend": (grant.mail_count or 0) < cim.MAX_PER_INVITE,
            "resend_after": after.isoformat() if after else None, "signup_closed": closed}


def site_name(db: Session, grant: AccessGrant) -> str | None:
    """Как назвать готовый кабинет в письме. None: приглашение не в готовый кабинет."""
    if not is_seat(db, grant):
        return None
    url = db.scalar(select(Site.url).where(Site.client_id == grant.invited_client_id))
    host = urlsplit(url or "").hostname
    return domain_names.display_domain(host) if host else grant.company
