"""Приглашение клиента из раздела «Клиенты» админки (поручение владельца 18.12.2026, пункт 4; миграция 0083).

Приглашение это строка access_grant вида client_invite: допуск к регистрации ровно одному адресу при любом режиме
регистрации с учетом режима оплаты. Владение адресом человек доказывает кодом входа на этот адрес (или
входом через Яндекс ID с этой почтой на домене Яндекса), поэтому ссылка в письме доступа не дает и токена в ней нет.

При обязательной оплате клиент создается заранее без владельца для записи оплаты, тариф не назначается повторно.
Старые приглашения без связи с оплатой остаются в списке, но не открывают регистрацию.

Правила:
- приглашают только новый адрес: аккаунт с этим ключом уже есть -> already_registered (не дублируем и не объединяем);
- одно действующее приглашение на адрес (already_invited); истекшее можно отправить заново (срок продлевается);
- при регистрации (access.apply_on_login, created) название компании становится названием клиента, имя и телефон
  контактом клиента (client_contacts.set_contacts), тариф назначается пакетом по началу обслуживания (решение 945,
  п. 7): «с регистрации» (день регистрации по Москве), «с даты» (дата из приглашения, но не раньше дня регистрации:
  дни до регистрации не идут), «после активации» (пакет не создается, карточка клиента предлагает активировать,
  activate); сайт только для админа: адрес сайта клиент вводит сам (там проверка и первая диагностика, put_site);
- вход уже существующего человека с ключом приглашения гасит приглашение, но его клиента не меняет;
- отмена удаляет строку (как у приглашения админа), след остается в журнале платформы без адресов;
- через KEEP после конца срока строка удаляется сама (purge_expired).
Этапы после регистрации («Добавил сайт», «Подключает аналитику»...) считает модуль списка клиентов, не этот.
"""
import re
import unicodedata
import uuid
from datetime import date, timedelta

from sqlalchemy import String, cast, delete, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from echo_api import access, hidden_projects, mail
from echo_api.models import AccessGrant, AppUser, Client, Membership, PlatformAuditLog, ServicePlan, Site, now
from echo_api.name_chars import has_format_char

KIND = "client_invite"
TTL = timedelta(days=14)
KEEP = timedelta(days=30)  # сколько хранится приглашение после срока, а контакт в нем после входа (Issue #997)
COMPANY_MAX = 200
NOTE_MAX = 500
START_MODES = ("signup", "admin", "date")
TRIAL_MAX_DAYS = 366
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
# адрес со схемой, почта и «домен.ру/путь»: из них почтовые программы делают ссылку. Имя вида «shop.ru» оставляем, как и
# «ул.Ленина/2»: кириллицей только настоящие зоны
_LINKISH = re.compile(r"://|www\.|@|(\w\.[a-z][a-z0-9-]+|\w\w\.(рф|рус|москва|онлайн|сайт|дети|орг|ком|бел|укр)|"
                      r"\d\.\d+\.\d+\.\d+)\.?(:\d+)?[/\\?#]", re.IGNORECASE)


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


def _linkish(value: str) -> bool:
    """Полноширинные «：／．＠» и точка «。» для почтовой программы те же знаки."""
    return _LINKISH.search(unicodedata.normalize("NFKC", value).replace("\u3002", ".")) is not None


def clean_company(raw) -> str | None:
    if raw is None:
        return None
    value = " ".join(str(raw).split())
    if has_format_char(value) or _CONTROL.search(value) or len(value) > COMPANY_MAX or _linkish(value):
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


def clean_plan(db: Session, raw, seen=None) -> ServicePlan | None:
    """Действующий тариф. seen: условия, которые видел сотрудник (service_package.SeenTerms)."""
    from echo_api import service_package as sp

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
    try:
        sp.check_seen(plan, seen)
    except sp.PackageError as e:
        raise InviteError(e.code, e.status) from None
    return plan


def clean_contact(name, phone) -> tuple[str | None, str | None]:
    """Имя и телефон контакта по правилам контакта клиента (решение 949): ошибка формата до создания приглашения, чтобы
    перенос при регистрации не падал."""
    from echo_api import client_contacts as cc

    try:
        return cc.clean_name(name), cc.clean_phone(phone)
    except cc.ContactError as e:
        raise InviteError(e.code) from None


def clean_note(raw) -> str | None:
    """Внутренний комментарий: одна строка без управляющих знаков, до 500 знаков. Клиенту и в письмо не уходит."""
    if raw is None:
        return None
    value = " ".join(str(raw).split())
    if _CONTROL.search(value) or len(value) > NOTE_MAX:
        raise InviteError("invalid_note")
    return value or None


def clean_terms(plan: ServicePlan | None, *, kind=None, price_minor=None, months=None, trial_days=None,
                start_mode=None, start_on: date | None = None, today: date | None = None) -> dict:
    """Условия пакета и начало обслуживания (решение 945, п. 7) в поля строки приглашения. Без тарифа условий нет.
    Цена фиксируется при приглашении (не передана: из тарифа), чтобы при регистрации назначилось то, что видел админ.
    Срок: месяцами у платного и бесплатного (не передан: срок тарифа), днями у пробного (обязателен). Дата начала
    не раньше сегодняшнего дня по Москве и не позже предела назначения пакета."""
    from echo_api import service_package as sp

    if plan is None:
        if any(v is not None for v in (kind, price_minor, months, trial_days, start_mode, start_on)):
            raise InviteError("terms_without_plan")
        return {}
    kind = kind or "paid"
    if kind not in sp.KINDS:
        raise InviteError("bad_kind")
    mode = start_mode or "signup"
    if mode not in START_MODES:
        raise InviteError("bad_start_mode")
    today = today or sp.today()
    if mode == "date":
        if not isinstance(start_on, date) or not today <= start_on <= today + timedelta(days=sp.START_FUTURE_DAYS):
            raise InviteError("bad_start")
    elif start_on is not None:
        raise InviteError("bad_start")
    try:
        if kind == "paid":
            cost = plan.price_minor if price_minor is None else sp.price(price_minor)
        elif price_minor is not None:
            raise InviteError("bad_price")  # у пробного и бесплатного цены нет (решение 945)
        else:
            cost = None
        if kind == "trial":
            if months is not None:
                raise InviteError("bad_term")
            days = sp._int(trial_days, 1, TRIAL_MAX_DAYS, "trial_needs_days")
            term = None
        else:
            if trial_days is not None:
                raise InviteError("bad_term")
            days = None
            term = None if months is None else sp._int(months, 1, 36, "bad_term")
    except sp.PackageError as e:
        raise InviteError(e.code) from None
    return {"package_kind": kind, "price_minor": cost, "term_months": term, "trial_days": days,
            "start_mode": mode, "start_on": start_on if mode == "date" else None}


def closed_for(db: Session, actor: AppUser | None, settings) -> bool:
    """Регистрация закрыта: приглашение этого сотрудника ее не откроет, только приглашение суперадмина (решение 894).
    Отключенный суперадмин ее тоже не открывает, как и при самом входе (access.registration_target)."""
    return access.signup_mode(db, settings)[0] == "closed" and (
        actor is None or actor.platform_role != "super_admin" or actor.disabled_at is not None)


def prepare_client(db: Session, actor: AppUser, company, plan, terms: dict) -> Client:
    """Создать пустую карточку для учета платежа. Ни владельца, ни допуска, ни письма на этом шаге нет."""
    from echo_api import service_package as sp
    from echo_api.auth_service import _new_slug

    if not company:
        raise InviteError("invalid_company")
    if not plan or terms.get("package_kind") != "paid":
        raise InviteError("paid_plan_required")
    client = Client(name=company, slug=_new_slug(db))
    db.add(client)
    db.flush()
    try:
        sp.assign(db, client.id, actor, plan.id, terms.get("start_on") or sp.today(),
                  price_minor=terms["price_minor"], months=terms["term_months"], reason="до приглашения")
    except sp.PackageError as e:
        raise InviteError(e.code, e.status) from None
    access.audit(db, actor, "client.prepare", client.id)
    return client


def _prepared(except_grant=None):
    """Только специально созданная пустая карточка. Потеря отметки подготовки закрывает доступ."""
    def marked(action):
        return select(PlatformAuditLog.id).where(
            PlatformAuditLog.action == action, PlatformAuditLog.object_id == cast(Client.id, String)).exists()

    active = access._active(select(AccessGrant.id).where(
        AccessGrant.kind == KIND, AccessGrant.invited_client_id == Client.id))
    if except_grant is not None:
        active = active.where(AccessGrant.id != except_grant)
    return select(Client).where(
        marked("client.prepare"), ~marked("client.claimed"), ~active.exists(),
        Client.internal.is_(False), Client.status.is_distinct_from("deleted"),
        ~select(Membership.user_id).where(Membership.client_id == Client.id).exists(),
        ~select(Site.id).where(Site.client_id == Client.id).exists())


def prepared_clients(db: Session) -> list[dict]:
    return [{"id": str(c.id), "name": c.name, "slug": c.slug}
            for c in db.scalars(_prepared().order_by(Client.created_at.desc(), Client.id))]


def paid_client(db: Session, client_id, except_grant=None) -> Client:
    """Доступ только к назначенной оплаченной карточке. После ожидания блокировки заново читаем допуски."""
    from echo_api.work_access import invitation_access

    if not client_id:
        raise InviteError("prepared_client_required", 409)
    cid = _uuid(client_id)
    db.execute(select(Client.id).where(Client.id == cid).with_for_update())
    client = db.scalar(_prepared(except_grant).where(Client.id == cid).execution_options(populate_existing=True))
    if client is None:
        raise InviteError("client_unavailable", 409)
    if not invitation_access(db, cid):
        raise InviteError("payment_required", 409)
    return client


def card_first(db: Session, grants) -> None:
    """Строка карточки, к которой привязано приглашение, до строки самого приглашения: новое приглашение держит
    карточку и ждет прежнее приглашение того же адреса (Issue #1514). Привязку ставит создание приглашения или первый
    вход, потом она не меняется, поэтому читать ее можно до блокировки. grants: запрос приглашений, первое из них."""
    cid = db.scalar(grants.with_only_columns(AccessGrant.invited_client_id))
    if cid is not None:
        db.execute(select(Client.id).where(Client.id == cid).with_for_update())


def status_of(grant: AccessGrant) -> str:
    if grant.used_at is not None:
        return "registered"
    if grant.expires_at is not None and grant.expires_at <= now():
        return "expired"
    return "invited"


def create(db: Session, actor: AppUser, *, email: str, identity: str, company: str | None, site_url: str | None,
           plan: ServicePlan | None, contact_name: str | None = None, contact_phone: str | None = None,
           note: str | None = None, terms: dict | None = None) -> AccessGrant:
    """Создать приглашение, не фиксируя транзакцию. Ключ человека блокируется через строки app_user и строку
    приглашения, поэтому два одновременных приглашения одного адреса дают одно (уникальный ключ kind + identity)."""
    if access.users_by_identity(db, identity, lock=True):
        raise InviteError("already_registered", 409)
    old = db.scalar(select(AccessGrant).where(AccessGrant.kind == KIND, AccessGrant.identity == identity)
                    .with_for_update().execution_options(**hidden_projects.SEE))
    if old is not None:
        if old.used_at is None and old.expires_at > now():
            raise InviteError("already_invited", 409)
        db.delete(old)  # истекшее или использованное (аккаунт с тех пор удален): начинаем заново
        db.flush()
    terms = terms or {}
    grant = AccessGrant(kind=KIND, identity=identity, label=email, created_by=actor.id, expires_at=now() + TTL,
                        company=company, site_url=site_url, plan_id=plan.id if plan else None, mail_count=0,
                        contact_name=contact_name, contact_phone=contact_phone, note=note, **terms)
    db.add(grant)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise InviteError("already_invited", 409) from None
    access.audit(db, actor, "client.invite", grant.id, company=company is not None, site=site_url is not None,
                 plan=plan is not None, contact=contact_name is not None or contact_phone is not None,
                 note=note is not None, kind=terms.get("package_kind"), start=terms.get("start_mode"))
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

    card_first(db, select(AccessGrant).where(AccessGrant.id == _uuid(invite_id), AccessGrant.kind == KIND))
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


def purge_expired(db: Session) -> tuple[int, int]:
    """Срок хранения, раз в сутки (audit_retention), без commit. Приглашение, по которому не вошли, удаляется целиком
    через KEEP после конца срока. После входа через KEEP стираются имя и телефон, если они не ушли в контакт клиента, а
    у приглашения без своего проекта и комментарий. Вернуть (удалено, очищено). Занятые строки ждут следующего раза."""
    edge = now() - KEEP
    mine = select(AccessGrant.id).where(AccessGrant.kind == KIND)
    alone = AccessGrant.invited_client_id.is_(None)
    old = db.scalars(mine.where(AccessGrant.used_at.is_(None), AccessGrant.expires_at < edge)
                     .with_for_update(skip_locked=True)).all()
    used = db.scalars(mine.where(AccessGrant.used_at < edge, or_(
        AccessGrant.contact_name.is_not(None), AccessGrant.contact_phone.is_not(None),
        alone & AccessGrant.note.is_not(None))).with_for_update(skip_locked=True)).all()
    if old:
        db.execute(delete(AccessGrant).where(AccessGrant.id.in_(old)))
        access.audit(db, None, "client.invite_expired", count=len(old))
    if used:
        db.execute(update(AccessGrant).where(AccessGrant.id.in_(used)).values(contact_name=None, contact_phone=None))
        db.execute(update(AccessGrant).where(AccessGrant.id.in_(used), alone).values(note=None))
    return len(old), len(used)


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
    # вошел уже существующий человек: номера проекта в приглашении нет, а почта, компания и сайт назвали бы скрытый
    owners = db.scalars(select(Membership.user_id).where(
        Membership.client_id.in_(hidden_projects.of(db)), Membership.role == "owner"),
        execution_options=hidden_projects.SEE).all()
    gone = set(owners) - set(owner_clients(db, owners))
    shown = or_(AccessGrant.used_by.is_(None), AccessGrant.used_by.not_in(gone))
    return list(db.scalars(select(AccessGrant).where(AccessGrant.kind == KIND, shown)
                           .order_by(AccessGrant.used_at.is_not(None), AccessGrant.created_at.desc(), AccessGrant.id)
                           .limit(limit)))


def apply_on_signup(db: Session, user: AppUser, keys: set, created: bool) -> int:
    """Из access.apply_on_login, до commit входа. Погасить действующие приглашения клиента на ключи человека; если
    аккаунт создан этим входом, перенести в его клиента название компании и тариф. Вернуть число погашенных."""
    from echo_api import client_seat
    from echo_api.work_access import enforcing

    if not keys:
        return 0
    mine = access._active(select(AccessGrant).where(AccessGrant.kind == KIND, AccessGrant.identity.in_(keys)))
    cards = sorted(set(db.scalars(mine.with_only_columns(AccessGrant.invited_client_id))) - {None})
    if cards:  # карточки раньше приглашений, как в card_first
        db.execute(select(Client.id).where(Client.id.in_(cards)).order_by(Client.id).with_for_update())
    grants = list(db.scalars(mine.order_by(AccessGrant.created_at).with_for_update()))
    if not grants:
        return 0
    current = now()
    client_id = None
    if created:
        owned = owner_clients(db, [user.id]).get(user.id)
        client_id = owned[0] if owned else None
    applied = False
    for grant in grants:
        if enforcing() and grant.invited_client_id is None:
            continue  # старый допуск не назначает тариф сотруднику
        if grant.invited_client_id not in (None, client_id) and client_seat.owned(db, grant.invited_client_id):
            client_seat.take(db, user, grant, created)  # проект ведет сотрудник: клиент входит в готовый кабинет
            continue
        if grant.invited_client_id is not None and grant.invited_client_id != client_id:
            # Вход сотрудника и вход существующего человека не присваивают им подготовленную карточку.
            continue
        grant.used_at, grant.used_by = current, user.id
        detail = {"created": created, "company": False, "contact": False, "plan": None}
        if client_id is not None and not applied:
            applied = True  # несколько приглашений на ключи одного человека: применяется самое раннее
            client = db.get(Client, client_id)
            if grant.invited_client_id is not None:
                # Пакет уже назначен до платежа. Не менять цену, срок, название и баланс при первом входе.
                if grant.contact_name or grant.contact_phone:
                    detail["contact"] = _set_contact(db, client, grant)
                access.audit(db, None, "client.claimed", client_id, invite_id=str(grant.id))
                detail["plan"] = "already_assigned"
                access.audit(db, None, "client.invite_used", grant.id, client_id=str(client_id), **detail)
                continue
            grant.invited_client_id = client_id  # к какому клиенту применено: ожидание активации только у него
            if grant.company and not has_format_char(grant.company):
                client.name = grant.company
                detail["company"] = True
            if grant.contact_name or grant.contact_phone:
                detail["contact"] = _set_contact(db, client, grant)
            if grant.plan_id is not None:
                if grant.start_mode == "admin":
                    detail["plan"] = "awaiting_activation"  # пакет создаст админ кнопкой «Активировать» (activate)
                else:
                    detail["plan"] = _assign_plan(db, client_id, grant, current)
        access.audit(db, None, "client.invite_used", grant.id, client_id=str(client_id) if client_id else None,
                     **detail)
    return sum(g.used_by == user.id for g in grants)


def _set_contact(db: Session, client: Client, grant: AccessGrant) -> bool:
    """Имя и телефон из приглашения в контакт клиента (решение 949, функция потока «Владельцы, почта и дубли»).
    Формат проверен при приглашении; если правило с тех пор стало строже, регистрация важнее контакта."""
    from echo_api import client_contacts as cc

    fields = {}
    if grant.contact_name:
        fields["name"] = grant.contact_name
    if grant.contact_phone:
        fields["phone"] = grant.contact_phone
    try:
        with db.begin_nested():
            cc.set_contacts(db, client, by=grant.created_by, **fields)
    except cc.ContactError:
        return False  # копия остается в приглашении: админ видит, что не перенеслось, и вводит контакт сам
    # после переноса источник контакта только клиент (решение 945, п. 7): копия в приглашении не расходится с ним
    grant.contact_name = grant.contact_phone = None
    return True


def start_day(grant: AccessGrant, today: date) -> date:
    """День начала обслуживания по приглашению: дата из приглашения, но не раньше сегодняшнего дня (регистрации или
    активации); иначе сегодня. Дни с отправки приглашения не идут ни в одном варианте (решение 945, п. 7)."""
    if grant.start_mode == "date" and grant.start_on is not None:
        return max(grant.start_on, today)
    return today


def _package_args(grant: AccessGrant, started_on: date) -> dict:
    """Условия пакета для service_package.assign. Строки до миграции 0096 условий не хранят: платный по тарифу."""
    kind = grant.package_kind or "paid"
    args = {"kind": kind}
    if grant.package_kind is not None:
        args["price_minor"] = grant.price_minor if kind == "paid" else None
    if kind == "trial":
        args["ends_on"] = started_on + timedelta(days=grant.trial_days - 1)
    elif grant.term_months is not None:
        args["months"] = grant.term_months
    return args


def _assign_plan(db: Session, client_id, grant: AccessGrant, at, actor=None) -> str:
    """Тариф из приглашения: пакет с вида, цены и срока приглашения с дня начала (start_day). Отказ (тариф стал
    неактивным) регистрацию не отменяет: вход важнее, тариф назначит админ; код отказа идет в журнал."""
    from echo_api import service_package as sp

    today = sp.today()
    started = start_day(grant, today)
    try:
        with db.begin_nested():
            sp.assign(db, client_id, actor, grant.plan_id, started, at=today, reason="приглашение",
                      **_package_args(grant, started))
    except sp.PackageError as e:
        return e.code
    grant.package_applied_at = at
    return "assigned"


def pending_for(db: Session, client_id, lock: bool = False) -> AccessGrant | None:
    """Приглашение, по которому создан этот клиент (invited_client_id) с началом «после активации», пакет еще не создан.
    Только пока у клиента не было ни одного пакета: назначенный вручную тариф заменяет ожидание. Вход уже
    существующего человека по приглашению клиента не создает, поэтому ожидания у его клиентов нет (приемка, С1)."""
    from echo_api.models import ServicePackage

    if db.scalar(select(ServicePackage.id).where(ServicePackage.client_id == client_id).limit(1)) is not None:
        return None
    query = (select(AccessGrant).where(AccessGrant.kind == KIND, AccessGrant.invited_client_id == client_id,
                                       AccessGrant.start_mode == "admin", AccessGrant.plan_id.is_not(None),
                                       AccessGrant.package_applied_at.is_(None))
             .order_by(AccessGrant.created_at, AccessGrant.id).limit(1))
    return db.scalar(query.with_for_update() if lock else query)


def pending_view(db: Session, client_id, money: bool) -> dict | None:
    """«Тариф ждет активации» в карточке клиента: тариф и условия из приглашения; цена тому, кто назначает тарифы."""
    grant = pending_for(db, client_id)
    if grant is None:
        return None
    plan = db.get(ServicePlan, grant.plan_id)
    out = {"invite_id": str(grant.id), "plan_title": plan.title if plan else None,
           "plan_active": bool(plan and plan.active), "kind": grant.package_kind or "paid",
           "term_months": grant.term_months if grant.term_months is not None else (plan.term_months if plan else None),
           "trial_days": grant.trial_days, "registered_at": grant.used_at.isoformat() if grant.used_at else None}
    if money:
        out["price_minor"] = grant.price_minor
    return out


def activate(db: Session, client_id, actor: AppUser) -> AccessGrant:
    """Кнопка «Активировать»: пакет по условиям приглашения с сегодняшнего дня по Москве. Клиент
    блокируется в service_package.assign; строка приглашения здесь, чтобы два нажатия не создали два пакета."""
    from echo_api import service_package as sp

    client = db.scalar(select(Client).where(Client.id == client_id).with_for_update())
    if client is None:
        raise InviteError("not_found", 404)
    grant = pending_for(db, client_id, lock=True)
    if grant is None:
        raise InviteError("nothing_to_activate", 409)
    today = sp.today()
    try:
        sp.assign(db, client_id, actor, grant.plan_id, today, at=today, reason="активация по приглашению",
                  **_package_args(grant, today))
    except sp.PackageError as e:
        raise InviteError(e.code, e.status) from None
    grant.package_applied_at = now()
    return grant
