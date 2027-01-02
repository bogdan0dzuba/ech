"""Список клиентов для админов, только чтение (docs/ADMIN.md, раздел 4а; Issue #192). Раздел «clients».

Оплат и статусов аккаунта здесь нет: они в схеме finance (Issue #93), экран берет их из раздела «ДДС и финансы», если он
открыт. Токены, пароли и логины Яндекса в список не попадают. Почта владельца (подтвержденный адрес) и способы входа
отдаются, чтобы админ знал, кто клиент и как с ним связаться; нет почты: null. Состояние четырех источников и этап
подключения: `client_stage`, подробности в карточке: `client_overview`. Числа Google никогда (решение 110).
"""
import logging
import re
import uuid
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, StrictBool, StrictStr
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from echo_api import (
    access,
    admin_engine_routes,
    client_asks,
    client_contacts,
    client_overview,
    client_seat,
    client_slug,
    client_stall,
    domain_moves,
    google_check,
    index_gate,
    outlook,
    projects,
    sites_overview,
    support,
    team_project,
)
from echo_api import brief as brief_svc
from echo_api import site_baseline as sb
from echo_api.admin_routes import Admin, require_admin, require_section, require_super, require_super_fresh
from echo_api.config import Settings, get_settings
from echo_api.database import get_db
from echo_api.models import AppUser, Client, Connection, Membership, Site, SupportSession, now
from echo_api.publishing import content
from echo_api.site_health import MSK

log = logging.getLogger("echo_api.clients")
router = APIRouter(prefix="/api/admin", dependencies=[Depends(require_admin)])
require_clients = require_section("clients")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
YANDEX = {"active": "connected", "needs_action": "action_required", "revoked": "revoked"}


def _items(db: Session, page: list[dict]) -> list[dict]:
    """Строки списка (и поля действий карточки) для уже посчитанных клиентов `client_overview`."""
    ids = [r["id"] for r in page]
    extra = {
        r[0]: r for r in db.execute(
            select(Client.id, Client.publishing_paused_at, Client.publishing_paused_reason,
                   Client.publishing_paused_role, Client.site_off_at,
                   select(func.max(AppUser.last_login_at))
                   .join(Membership, Membership.user_id == AppUser.id)
                   .where(Membership.client_id == Client.id)
                   .scalar_subquery(),
                   Connection.status)
            .outerjoin(Connection, (Connection.client_id == Client.id) & (Connection.provider == "yandex"))
            .where(Client.id.in_(ids))
        ).all()
    } if ids else {}
    unissued = domain_moves.unissued_ids(db) if ids else {}
    sources = {uuid.UUID(e.object_id): uuid.UUID(e.detail["client_id"])
               for e in db.scalars(domain_moves.open_preparations()) if e.detail.get("client_id")} if unissued else {}
    existing = set(db.scalars(select(Client.id).where(Client.id.in_(list(sources.values())),
                                                      Client.status.is_distinct_from("deleted")))) if sources else set()
    blocked = client_slug.blocked_ids(db, ids)
    baselines = sb.list_states(db, ids)  # исходный срез: кто ждет его перед первой статьей (#625)
    gate_closed = index_gate.closed_ids(db, ids)  # калитка индексации закрыта (Issue #609)
    items = []
    for r in page:
        _id, paused_at, paused_reason, paused_role, site_off_at, login, status = extra[r["id"]]
        owner = r["owner"]
        items.append({
            "id": str(r["id"]),
            "name": r["name"],
            "slug": r["slug"],  # имя папки статей content/<slug>/ (Issue #457)
            # null: переименовать можно; иначе код причины (статьи, блог, выгрузка брифа, наш сайт)
            "slug_locked": "slug_public_repo" if r["slug"] in client_slug.PUBLIC_REPO_CLIENTS else blocked.get(r["id"]),
            "site_url": r["site_url"],
            "created_at": r["created_at"].isoformat(),
            "last_login_at": login.isoformat() if login else None,  # нет входов: null, не «давно»
            "yandex": YANDEX.get(status) if status else None,  # null: подключения нет
            "publishing_paused": None if paused_at is None else {
                "at": paused_at.isoformat(), "reason": paused_reason or "", "by": paused_role},
            # сайт отключен владельцем проекта (решение 917): вся работа стоит, источники станут устаревшими
            "site_off": None if site_off_at is None else {"at": site_off_at.isoformat()},
            "baseline": baselines[r["id"]],
            # отметка калитки индексации: true только у включенной и закрытой; выпуск она не останавливает
            "index_gate_closed": r["id"] in gate_closed,
            # владелец для связи: почта подтвержденная или null, способы входа, число людей клиента
            "owner": None if owner is None else {
                "name": owner["name"], "email": owner["email"], "email_state": owner["email_state"],
                "yandex_email": owner["yandex_email"], "login_methods": owner["login_methods"],
                "is_staff": owner["is_staff"], "members": owner["members"], "registered_at": owner["registered_at"],
                "last_login_at": owner["last_login_at"]},
            # absent (людей нет), no_email, pending, yandex_only, verified (client_contacts, решение 949)
            "owner_state": r["owner_state"],
            "duplicates": r["duplicates"],  # id других клиентов с тем же сайтом: возможный дубль, только подсказка
            # последняя активность в кабинете этого клиента (решение 945): только запросы его людей к кабинету
            "last_activity_at": r["last_activity_at"],
            # тариф без цены (цена видна в окне тарифа): вид, начало, последний день, дней осталось
            "plan": None if r["plan"] is None else {k: r["plan"][k] for k in (
                "title", "kind", "started_on", "ends_on", "days_left", "articles_per_month")},
            "internal": r["internal"],
            "test": r["test"],  # тестовый проект команды: метка для списков, работу проекта не меняет
            "test_tag": r["test_tag"],  # training, not_client; null: просто «Тест» или метки нет
            "archived": r["archived"],  # убран из списка: виден в отборе «Архив», работу проекта не меняет
            **({"hidden": True} if r["hidden"] else {}),  # скрыт от команды: такую строку получает только суперадмин
            "commerce": ("registered" if unissued.get(_id) == "pending" else "ended")
            if _id in unissued else r["commerce"],
            **({"domain_move": unissued[_id]} if _id in unissued else {}),
            **({"domain_move_source_id": str(sources[_id]), "domain_move_source_deleted": sources[_id] not in existing}
               if _id in sources else {}),
            "stage": r["stage"],
            "sources": {k: v["state"] for k, v in r["sources"].items()},  # metrika, webmaster, gsc, ga4
            # подробности значков (решение 946): причина, дата последней проверки, у Метрики визиты последних дней.
            # Google: дата проверки доступа, не данных (решение 110)
            "source_details": {k: {"reason": v["reason"], "checked_at": v["checked_at"], "checked": v["checked"],
                                   "grace": bool(v.get("grace")),  # разовая техническая ошибка при недавних числах
                                   **({"fresh_visits": v.get("fresh_visits")} if k == "metrika" else {})}
                               for k, v in r["sources"].items()},
            "publish": r["publish"],  # connected, manual, ...; null: нет сайта или проверка не вышла
            "ready": r["ready"],  # «Готов к работе»: аналитика подключена и публикация работает (решение 926)
            "problem": r["problem"],
        })
    return items


def _stalls(db: Session) -> dict[uuid.UUID, list[dict]]:
    """Открытые остановки по клиентам, самая давняя первой: тот же журнал, что у очереди оператора."""
    out: dict[uuid.UUID, list[dict]] = {}
    for x in client_stall.queue(db, now()):
        out.setdefault(uuid.UUID(x["client_id"]), []).append(
            {k: x[k] for k in ("step", "title", "text", "who", "since", "hours")})
    return out


def _seen(db: Session, user: AppUser, roles: dict) -> set[uuid.UUID]:
    """Проекты, чьи числа открыты сотруднику и в его кабинете: свои, остальные с адресом сайта, общий."""
    shared = team_project.shared(db, user)
    return set(roles) | {c.id for c, *_ in team_project.led(db, user)} | ({shared[0].id} if shared else set())


def _visit_counts(db: Session, user: AppUser, ids: list, roles: dict) -> dict[uuid.UUID, int]:
    """Визиты за неделю для порядка строк: те же числа и проекты, что в самой строке. Сбой список не роняет."""
    try:
        with db.begin_nested():
            seen = _seen(db, user, roles)
            ids = [i for i in ids if i in seen]
            sites = {s.client_id: s for s in db.scalars(select(Site).where(Site.client_id.in_(ids)))}
            return {cid: v["count"] for cid, v in sites_overview._visits(db, sites, ids).items()}
    except Exception as exc:  # noqa: BLE001 - в журнале только тип ошибки
        log.warning("визиты для порядка «Клиентов» не прочитаны (%s)", type(exc).__name__)
        return {}


def _summaries(db: Session, user: AppUser, ids: list, roles: dict) -> dict[str, dict]:
    """Следующее действие, тариф, визиты, отчет и подключения каждой строки: расчет «Моих сайтов». Визиты только у
    проектов, которые открыты сотруднику и в его кабинете (свои, коллег, общий, решения 1240 и 1442): числа остальных
    клиентов видны через режим «поддержка» с записью в журнал. Сбой сводки список не роняет: у строк summary null."""
    try:
        with db.begin_nested():
            seen = _seen(db, user, roles)
            clients = {c.id: c for c in db.scalars(select(Client).where(Client.id.in_(ids)))}
            members = [(clients[i], roles.get(i, "none")) for i in ids if i in clients]
            rows = sites_overview.for_clients(db, user, members)
            return {r["id"]: r if uuid.UUID(r["id"]) in seen else {**r, "visits": None} for r in rows}
    except Exception as exc:  # noqa: BLE001 - в журнале только тип ошибки
        log.warning("сводка строк «Клиентов» не прочитана (%s)", type(exc).__name__)
        return {}


def _asked(row: dict) -> bool:
    """В своем, тестовом и архивном проекте просить некого: не подсвечиваем."""
    return not (row["internal"] or row["test"] or row["archived"])


def _asks(db: Session, ids: list) -> dict | None:
    """Что пора отправить клиенту (client_asks). Сбой список не роняет: у строк asks null."""
    try:
        with db.begin_nested():
            return client_asks.briefly(db, ids)
    except Exception as exc:  # noqa: BLE001 - в журнале только тип ошибки
        log.warning("просьбы к клиентам не прочитаны (%s)", type(exc).__name__)
        return None


def _facts(db: Session, client_id) -> dict | None:
    """Хватит ли сведений о компании на статьи (client_asks). Сбой карточку не роняет: строки просто нет."""
    try:
        with db.begin_nested():
            return client_asks.facts_line(db, client_id)
    except Exception as exc:  # noqa: BLE001 - в журнале только тип ошибки
        log.warning("запас фактов клиента не посчитан (%s)", type(exc).__name__)
        return None


@router.get("/clients")
def clients_list(
    limit: int = Query(100, ge=1, le=200),
    offset: int = Query(0, ge=0, le=100000),
    q: str = Query("", max_length=100),  # название, сайт, почта и имя владельца, контакт клиента (имя, почта, телефон)
    stage: str | None = Query(None, pattern="^(registered|site_added|connecting|analytics_connected)$"),
    problem: bool = False,  # только с проблемой: источник в сбое или публикация сломана
    no_email: bool = False,  # только без подтвержденной почты владельца
    dup: bool = False,  # только возможные дубли: тот же сайт у другого клиента (решение 949)
    view: str = Query("all", pattern="^(all|mine|stalls|wait|tests|archive)$"),  # client_overview.build_rows
    reason: str | None = Query(None, pattern="^(%s)$" % "|".join(admin_engine_routes.REASONS)),  # из «Состояния движка»
    sort: str = Query("created", pattern="^(created|activity|name|domain|stage|email|waiting|visits|plan|lead)$"),
    dir: str = Query("desc", pattern="^(asc|desc)$"),  # noqa: A002 - имя параметра запроса
    admin: Admin = Depends(require_clients),
    db: Session = Depends(get_db),
):
    """Список клиентов для админки (раздел «Клиенты»): основное сразу, подробности в карточке `/clients/{id}/overview`.
    Поиск, фильтры и сортировка на сервере по всем клиентам; страница режется после них. Нет значения (нет почты,
    сайта, входов) в конце сортировки и в ответе null."""
    if re.search(r"[\x00-\x1f\x7f]", q):
        raise HTTPException(422, "bad_q")  # управляющие символы (NUL роняет базу) в поиске не нужны
    # «Состояние движка» видит только владелец платформы, отбор по его причинам тоже
    if reason and admin.user.platform_role != "super_admin":
        raise HTTPException(403, "super_admin_only")
    only = admin_engine_routes.clients_with(db, reason) if reason else None
    stalls = _stalls(db)
    # пустой проект сотрудника, по которому очередь все же напоминает (заполнен бриф), в списке остается
    empty = client_overview.empty_staff_ids(db) - set(stalls)
    roles = {client.id: role for client, role in projects.memberships(db, admin.user)}
    archived = client_overview.archived_ids(db)
    shown = Client.id.in_(archived) if view == "archive" else Client.id.not_in(empty | archived)
    total = db.scalar(select(func.count()).select_from(Client).where(shown))
    rows, counts = client_overview.build_rows(db, q, stage, problem, no_email, sort, dir == "desc", dup, empty,
                                              view, set(roles), stalls,
                                              lambda ids: _visit_counts(db, admin.user, ids, roles), only)
    page = rows[offset:offset + limit]
    items = _items(db, page)
    summaries = _summaries(db, admin.user, [r["id"] for r in page], roles)
    asks = _asks(db, [r["id"] for r in page if _asked(r)])
    for item, row in zip(items, page, strict=True):
        item["asks"] = None if asks is None else asks.get(row["id"], [])
        item["summary"] = summaries.get(item["id"])  # null: сводка не прочиталась
        item["stalls"] = row["stalls"]
    summary = db.execute(
        select(
            func.count(Site.id),
            func.count(Connection.id).filter(Connection.status == "active"),
        )
        .select_from(Client)
        .outerjoin(Site, Site.client_id == Client.id)
        .outerjoin(Connection, (Connection.client_id == Client.id) & (Connection.provider == "yandex"))
        .where(shown)
    ).one()
    return {
        "total": total,
        "new": client_overview.new_clients(db),  # проекты клиентов за 7 дней, от поиска не зависит
        "with_site": summary[0],
        "yandex_connected": summary[1],
        "matched": len(rows),
        "counts": counts,  # по поиску: views (по отборам); внутри отбора этапы, с проблемой, без почты
        "can_rename_slug": admin.user.platform_role == "super_admin",  # кнопка; решение всегда у сервера
        "items": items,
    }


@router.get("/clients/{client_id}/overview")
def client_overview_card(client_id: str, admin: Admin = Depends(require_clients), db: Session = Depends(get_db),
                         settings: Settings = Depends(get_settings)):
    """Карточка клиента: кто, как связаться, что подключено, какие данные идут, где проблема, что делать дальше.
    Числа Google не отдаются (решение 110); оплаты в разделе «ДДС и финансы»."""
    client = _client(db, client_id)
    tariffs = access.may(db, admin.user, "finance", "receipts", "service_packages")
    data = client_overview.card(db, client, tariffs=tariffs)
    data["row"] = _items(db, client_overview.rows_for(db, [client.id]))[0]  # поля строки списка: паузы, срез, slug
    # следующий шаг, подключения и отчет: тот же расчет, что в строке списка; null: не прочитался
    roles = {c.id: role for c, role in projects.memberships(db, admin.user)}
    data["row"]["summary"] = _summaries(db, admin.user, [client.id], roles).get(str(client.id))
    asks = _asks(db, [client.id] if _asked(data["row"]) else [])
    data["row"]["asks"] = None if asks is None else asks.get(client.id, [])
    data["facts"] = _facts(db, client.id) if _asked(data["row"]) else None
    ahead = outlook.view(db, client.id, now().astimezone(MSK).date())
    data["outlook_behind"] = ahead["days"] if ahead["behind"] else None  # только команде: дней без людей из поиска
    data["can_rename_slug"] = admin.user.platform_role == "super_admin"
    data["login"] = client_seat.state(db, client, admin.user, settings)  # вход клиента в кабинет сотрудника
    return data


class PauseIn(BaseModel):
    reason: StrictStr


class ContactsIn(BaseModel):
    """Поле не передано: не меняется; null или пустая строка: стереть."""
    name: StrictStr | None = None
    email: StrictStr | None = None
    phone: StrictStr | None = None
    referred_by: uuid.UUID | None = None  # кто из сотрудников привел клиента


@router.put("/clients/{client_id}/contacts")
def put_contacts(client_id: str, body: ContactsIn, admin: Admin = Depends(require_clients),
                 db: Session = Depends(get_db)):
    """Контакт для связи по клиенту: имя, почта, телефон (решение 949). Почта контакта не способ входа и не
    подтверждается; почта владельца для входа меняется только самим владельцем кодом в «Настройках». В журнал
    платформы только факт и какие поля менялись, без значений (ПДн)."""
    given = body.model_dump(exclude_unset=True)
    client = db.get(Client, _client(db, client_id).id, with_for_update=True, populate_existing=True)
    if client is None or client.status == "deleted":
        raise HTTPException(409, "client_deleted")
    try:
        changed = client_contacts.set_contacts(db, client, by=admin.user.id,
                                               **{k: v for k, v in given.items() if k != "referred_by"})
    except client_contacts.ContactError as e:
        db.rollback()
        raise HTTPException(422, e.code) from None
    if "referred_by" in given and body.referred_by != client.referred_by:
        if body.referred_by and not access.is_staff(db, body.referred_by):
            db.rollback()
            raise HTTPException(409, "referrer_unavailable")
        client.referred_by, changed = body.referred_by, True
    if changed:
        access.audit(db, admin.user, "client.contacts", client.id, fields=sorted(given))
    db.commit()
    return {"contacts": client_contacts.contacts(client), "changed": changed,
            "referred_by": client_contacts.referrer(db, client)}


class TestIn(BaseModel):
    test: StrictBool
    tag: Literal["training", "not_client"] | None = None  # вид метки; null: просто «Тест»


@router.post("/clients/{client_id}/test")
def put_test(client_id: str, body: TestIn, admin: Admin = Depends(require_clients), db: Session = Depends(get_db)):
    """Метка «тестовый проект»: списки команды ставят его отдельно от клиентов, очередь застоев его не считает.
    Работу проекта (статьи, публикации, аналитику) метка не меняет и снимается так же."""
    client = _client(db, client_id, lock=True)
    if client.status == "deleted":
        raise HTTPException(409, "client_deleted")
    tag = body.tag if body.test else None
    if (client.test, client.test_tag) != (body.test, tag):
        client.test, client.test_tag = body.test, tag
        access.audit(db, admin.user, "client.test", client.id, test=body.test, **({"tag": tag} if tag else {}))
        db.commit()
    return {"test": client.test, "tag": client.test_tag}


class ArchiveIn(BaseModel):
    archived: StrictBool


@router.post("/clients/{client_id}/archive")
def put_archive(client_id: str, body: ArchiveIn, admin: Admin = Depends(require_clients),
                db: Session = Depends(get_db)):
    """Убрать проект из списка «Клиенты» в архив или вернуть. Ничего не удаляет и работу проекта не останавливает:
    проект уходит из списка, переключателя сайтов сотрудника, очереди застоев и ее оповещений. Клиента с действующим
    платным тарифом в архив не убрать: о его остановках команда бы не узнала."""
    client = _client(db, client_id, lock=True)
    if client.status == "deleted":
        raise HTTPException(409, "client_deleted")
    plan = client_overview.plans(db, [client.id]).get(client.id)
    if body.archived and not client.test and client_overview.pays(plan):
        raise HTTPException(409, "client_pays")
    # сравниваем с действующим архивом, а не с отметкой: ее мог пересилить тариф, тогда день отметки нужен новый
    if (client.id in client_overview.archived_ids(db)) != body.archived:
        client.archived_at = now() if body.archived else None
        access.audit(db, admin.user, "client.archive", client.id, archived=body.archived)
        db.commit()
    return {"archived": body.archived}


class HiddenIn(BaseModel):
    hidden: StrictBool


@router.post("/clients/{client_id}/hidden")
def put_hidden(client_id: str, body: HiddenIn, admin: Admin = Depends(require_super), db: Session = Depends(get_db)):
    """Скрыть проект от остальных администраторов или показать снова (Issue #1671, `hidden_projects`). Работу проекта не
    меняет. Общий сайт команды и сайт самой компании не скрыть: в них команда работает. Платящего клиента тоже: его
    некому было бы вести; своему тестовому проекту тариф не мешает."""
    # key_share: вход в поддержку держит свой прежний сеанс и ссылается на клиента, а мы дальше ждем этот сеанс
    client = _client(db, client_id, lock={"key_share": True})
    if client.hidden != body.hidden and domain_moves.open_for(db, client.id):
        raise HTTPException(409, "domain_move_pending")  # пара карточек видна или скрыта только вместе
    if body.hidden:
        if client.status == "deleted":
            raise HTTPException(409, "client_deleted")
        if client.internal or client.id == team_project.configured_id(db):
            raise HTTPException(409, "client_shared")
        if not client.test and client_overview.pays(client_overview.plans(db, [client.id]).get(client.id)):
            raise HTTPException(409, "client_pays")
    if client.hidden != body.hidden:
        client.hidden = body.hidden
        # и при показе тоже: сеанс, начатый в миг скрытия, не должен ожить
        for uid in db.scalars(select(SupportSession.admin_user_id).where(
                SupportSession.client_id == client.id, SupportSession.ended_at.is_(None))).all():
            support.end_open(db, uid, "project_hidden", client.id)
        access.audit(db, admin.user, "client.hidden", client.id, hidden=body.hidden)
        db.commit()
    return {"hidden": client.hidden}


def _client(db: Session, client_id: str, lock: bool | dict = False) -> Client:
    try:
        cid = uuid.UUID(client_id)
    except ValueError:
        raise HTTPException(404, "not_found") from None
    client = db.get(Client, cid, populate_existing=True, with_for_update=lock)
    if client is None:
        raise HTTPException(404, "not_found")
    return client


def _view(client: Client) -> dict:
    if client.publishing_paused_at is None:
        return {"publishing_paused": None}
    return {"publishing_paused": {"at": client.publishing_paused_at.isoformat(),
                                  "reason": client.publishing_paused_reason or "",
                                  "by": client.publishing_paused_role}}


def _reason(text: str, limit: int) -> str:
    """Причина паузы, ее увидит клиент: одной строкой, не пустая."""
    reason = " ".join(text.split())
    if not reason:
        raise HTTPException(400, "reason_required")
    if len(reason) > limit:
        raise HTTPException(400, "reason_too_long")
    try:
        reason.encode("utf-8")
    except UnicodeEncodeError:
        raise HTTPException(400, "invalid_reason") from None
    if _CONTROL.search(reason):
        raise HTTPException(400, "invalid_reason")
    return reason


@router.post("/clients/{client_id}/publishing/pause")
def pause_publishing(client_id: str, body: PauseIn, admin: Admin = Depends(require_clients),
                     db: Session = Depends(get_db)):
    """Пауза публикаций клиента от имени админа с причиной. Клиент такую паузу не снимает.
    Журнал: клиента (с причиной) и платформы (только факт)."""
    reason = _reason(body.reason, 500)
    client = _client(db, client_id)
    if not content.set_pause(db, client.id, user_id=admin.user.id, role="admin", reason=reason, now=now()):
        db.rollback()
        raise HTTPException(409, "already_paused")
    access.audit(db, admin.user, "client.pause", client.id)  # причина в журнале клиента, в платформенном только факт
    db.commit()
    return _view(_client(db, client_id))


@router.post("/clients/{client_id}/publishing/resume")
def resume_publishing(client_id: str, admin: Admin = Depends(require_clients), db: Session = Depends(get_db)):
    client = _client(db, client_id)
    if not content.clear_pause(db, client.id, user_id=admin.user.id, role="admin", now=now()):
        db.rollback()
        raise HTTPException(409, "not_paused")
    access.audit(db, admin.user, "client.resume", client.id)
    db.commit()
    return _view(_client(db, client_id))


class GoogleCheckIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    result: Literal["clean", "found"]
    note: StrictStr = ""  # что написал Google; только у found


@router.get("/clients/{client_id}/google-check")
def google_check_get(client_id: str, admin: Admin = Depends(require_clients), db: Session = Depends(get_db)):
    """Ссылки на два отчета Search Console о санкциях и последняя отметка сотрудника (Issue #2037)."""
    return google_check.view(db, _client(db, client_id).id)


@router.post("/clients/{client_id}/google-check")
def google_check_mark(client_id: str, body: GoogleCheckIn, admin: Admin = Depends(require_clients),
                      db: Session = Depends(get_db)):
    """Сотрудник посмотрел отчеты: пусто или есть запись. Запись ставит паузу публикаций, ее текст становится причиной.
    Текст только в журнале клиента, в платформенном факт."""
    if body.result == google_check.CLEAN and body.note:
        raise HTTPException(400, "note_not_expected")
    note = _reason(body.note, google_check.MAX_NOTE) if body.result == google_check.FOUND else ""
    client = _client(db, client_id)
    paused = google_check.mark(db, client.id, admin.user.id, body.result, note, now())
    access.audit(db, admin.user, "client.google_check", client.id, result=body.result)
    if paused:
        access.audit(db, admin.user, "client.pause", client.id)
    db.commit()
    return {**google_check.view(db, client.id), "paused_now": paused}


class BriefShaIn(BaseModel):
    sha: StrictStr  # полный sha256 версии (`full_sha`): короткий хеш допуском быть не может


@router.get("/clients/{client_id}/brief-public")
def brief_public(client_id: str, admin: Admin = Depends(require_clients), db: Session = Depends(get_db)):
    """Облачный бриф клиента для просмотра владельцем до первой выгрузки (решение 20, Issue #96)."""
    client = _client(db, client_id)
    return brief_svc.public_state(db, client.id)


@router.post("/clients/{client_id}/brief-public/approve")
def brief_public_approve(client_id: str, body: BriefShaIn, admin: Admin = Depends(require_super),
                         db: Session = Depends(get_db)):
    """Только владелец (super_admin) с действующей сессией (передача брифа за пределы России).
    Просмотрено: версия с полным хешем sha.
    Правка облачного поля делает просмотр недействительным."""
    client = _client(db, client_id)
    try:
        state = brief_svc.approve_public(db, client.id, admin.user.id, body.sha)
    except brief_svc.BriefError as e:
        db.rollback()
        raise HTTPException(409 if e.code != "no_brief" else 404, e.code) from None
    access.audit(db, admin.user, "brief.approve", client.id, sha=body.sha)
    db.commit()
    return state


class BriefExportIn(BriefShaIn):
    recipient: StrictStr  # получатель из brief.RECIPIENTS: называется явно, значения по умолчанию нет (решение 87)


_BRIEF_CODES = {"no_brief": 404, "not_found": 404, "bad_recipient": 422}


@router.post("/clients/{client_id}/brief-public/export")
def brief_public_export(client_id: str, body: BriefExportIn, admin: Admin = Depends(require_super_fresh),
                        db: Session = Depends(get_db)):
    """Только владелец (super_admin) (передача брифа за пределы России). Отдать текст для файла
    content/<клиент>/brief-public.md и записать выгрузку в журнал brief_export (только просмотренная версия, только
    названному получателю)."""
    client = _client(db, client_id)
    # выгрузка закрепляет slug (путь файла): случайный сначала заменяется именем из адреса сайта (решение 825), отказ
    # ниже откатывает и назначение
    client_slug.auto_assign(db, client.id)
    try:
        state = brief_svc.export_public(db, client.id, body.sha, admin.user.id, body.recipient)
    except brief_svc.BriefError as e:
        db.rollback()
        raise HTTPException(_BRIEF_CODES.get(e.code, 409), e.code) from None
    access.audit(db, admin.user, "brief.export", client.id, sha=body.sha, recipient=body.recipient,
                 schema=brief_svc.EXPORT_SCHEMA_VERSION)
    db.commit()
    return state


def _exports_view(db: Session, client_ref: str, admin: Admin) -> dict:
    return {"client_ref": client_ref, "schema_version": brief_svc.EXPORT_SCHEMA_VERSION,
            "can_mark": admin.user.platform_role == "super_admin",  # отметку ставит только владелец, сервер проверит
            "recipients": [{"id": k, "label": v} for k, v in brief_svc.RECIPIENTS.items()],
            "outstanding": brief_svc.outstanding_copies(db, client_ref),
            "items": [brief_svc.export_view(e) for e in brief_svc.exports(db, client_ref)]}


def _uuid(value: str) -> uuid.UUID:
    try:
        return uuid.UUID(value)
    except ValueError:
        raise HTTPException(404, "not_found") from None


@router.get("/clients/{client_id}/brief-exports")
def brief_exports(client_id: str, admin: Admin = Depends(require_clients), db: Session = Depends(get_db)):
    """Журнал выгрузки облачного брифа клиента: что, кому, кто разрешил, удалена ли копия у получателя."""
    return _exports_view(db, str(_client(db, client_id).id), admin)


@router.get("/brief-exports")
def brief_exports_by_ref(client_ref: str = Query(..., max_length=64), admin: Admin = Depends(require_clients),
                         db: Session = Depends(get_db)):
    """Тот же журнал по client_ref: работает и после удаления клиента (заявка на удаление хранит client_ref)."""
    return _exports_view(db, str(_uuid(client_ref)), admin)


@router.post("/brief-exports/{export_id}/copy-deleted")
def brief_export_copy_deleted(export_id: str, admin: Admin = Depends(require_super_fresh),
                              db: Session = Depends(get_db)):
    """Копия удалена у получателя (файл и история): отметка закрывает эту и более ранние выгрузки клиента тому же
    получателю. Только super_admin: отметка это часть исполнения заявки на удаление (решение 79)."""
    try:
        rows = brief_svc.mark_copy_deleted(db, _uuid(export_id), admin.user.id)
    except brief_svc.BriefError as e:
        db.rollback()
        raise HTTPException(_BRIEF_CODES.get(e.code, 409), e.code) from None
    ref = rows[0].client_ref
    access.audit(db, admin.user, "brief.copy_deleted", ref, count=len(rows), recipient=rows[0].recipient)
    db.commit()
    return _exports_view(db, ref, admin)


class SlugIn(BaseModel):
    slug: StrictStr


@router.post("/clients/{client_id}/slug")
def rename_slug(client_id: str, body: SlugIn, admin: Admin = Depends(require_super_fresh),
                db: Session = Depends(get_db)):
    """Переименовать slug клиента (Issue #457): только super_admin, только пока к slug ничего не
    привязано (client_slug). Журнал: платформы (старый и новый slug) и клиента. Тексты ошибок: {"error": код}."""
    client = _client(db, client_id)
    try:
        old, new = client_slug.rename(db, client.id, body.slug)
        access.audit(db, admin.user, "client.slug", client.id, old=old, new=new)
        content.audit(db, client.id, "slug_renamed", role="admin", user_id=admin.user.id, now=now(), old=old, new=new)
        db.commit()
    except client_slug.SlugError as e:
        db.rollback()
        raise HTTPException(e.status, e.code) from None
    except IntegrityError:  # гонка с другим переименованием или созданием клиента на тот же slug
        db.rollback()
        raise HTTPException(409, "slug_taken") from None
    return {"slug": new, "previous": old}
