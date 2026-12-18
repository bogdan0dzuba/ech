"""Список и карточка клиентов для админов: кто клиент, как связаться, что подключено, где проблема, что делать дальше
(раздел «Клиенты», docs/ADMIN.md, раздел 4а). Только чтение, раздел «clients».

Что отдается человеку: почта владельца клиента (подтвержденный кодом адрес, `app_user.email`), способы входа, даты,
тариф из пакета услуги. Нет почты: `email` равен null, это «нет данных», а не пустая строка. Токенов, паролей и секретов
здесь нет. Деньги и оплаты не отдаются: они в схеме finance и в разделе «ДДС и финансы» (экран соединяет их сам, если
раздел открыт админу). Числа Google не отдаются никогда, как и режиму «поддержка» (решение 110): состояние и выбор.
"""
import uuid
from datetime import UTC, datetime

from sqlalchemy import case, func, or_, select
from sqlalchemy.orm import Session

from echo_api import client_stage as stage_mod
from echo_api import site_health as sh
from echo_api.models import AppUser, Client, Connection, Membership, ServicePackage, Site

SORTS = ("created", "activity", "name", "domain", "stage", "email")
_SEARCH_MAX = 100


def login_methods(user: AppUser) -> list[str]:
    """Способы входа человека: yandex (Яндекс ID), email (почта и одноразовый код). Новые способы (постоянный пароль и
    другие) добавляются здесь: экран показывает то, что вернула эта функция."""
    out = []
    if user.yandex_uid:
        out.append("yandex")
    if user.email:
        out.append("email")
    return out


def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def owners(db: Session, client_ids) -> dict[uuid.UUID, dict]:
    """Владелец клиента для связи: человек с ролью owner (самый ранний), иначе самый ранний участник. Последняя
    активность (решение 945): самое позднее `membership.last_active_at` участников этого клиента, то есть их
    собственные запросы к кабинету этого клиента; вход, касание сессии в админке, режим поддержки и фоновые процессы
    активностью не считаются. Истории до 0092 нет: null. Клиента без участников в ответе нет."""
    ids = list(client_ids)
    if not ids:
        return {}
    rows = db.execute(
        select(Membership.client_id, Membership.role, Membership.last_active_at, AppUser)
        .join(AppUser, AppUser.id == Membership.user_id)
        .where(Membership.client_id.in_(ids))
        .order_by(Membership.client_id, case((Membership.role == "owner", 0), else_=1), AppUser.created_at, AppUser.id)
    ).all()
    out: dict[uuid.UUID, dict] = {}
    for cid, _role, active_at, user in rows:
        moment = _aware(active_at)
        if cid in out:
            out[cid]["members"] += 1
            if moment is not None and (out[cid]["_active"] is None or moment > out[cid]["_active"]):
                out[cid]["_active"] = moment
            continue
        out[cid] = {
            "user_id": str(user.id),
            "email": user.email,  # подтвержденный адрес или null
            "yandex_login": user.yandex_login,
            "login_methods": login_methods(user),
            "is_staff": user.platform_role != "client",
            "disabled": user.disabled_at is not None,
            "registered_at": user.created_at.isoformat() if user.created_at else None,
            "last_login_at": user.last_login_at.isoformat() if user.last_login_at else None,
            "_active": moment,
            "members": 1,
        }
    for row in out.values():
        active = row.pop("_active")
        row["last_activity_at"] = active.isoformat() if active else None
    return out


def plans(db: Session, client_ids) -> dict[uuid.UUID, dict]:
    """Действующий (не закрытый) пакет услуги: название тарифа и условия. Нет пакета: клиента нет в ответе."""
    ids = list(client_ids)
    if not ids:
        return {}
    rows = db.scalars(select(ServicePackage).where(
        ServicePackage.client_id.in_(ids), ServicePackage.closed_at.is_(None)))
    from echo_api import service_package as sp

    on = sp.today()
    out = {}
    for p in rows:
        last = sp.last_day(p)
        out[p.client_id] = {"title": p.plan_title, "articles_per_month": p.articles_per_month,
                            "term_months": p.term_months, "started_on": p.started_on.isoformat(), "kind": p.kind,
                            "ends_on": last.isoformat(), "days_left": (last - on).days + 1}
    return out


COMMERCE = ("registered", "trial", "active", "suspended", "ended", "internal")


def commerce_of(status: str | None, internal: bool, plan: dict | None, on=None) -> str:
    """Коммерческий статус клиента (решение 945, п. 4): завершено и приостановлено старше отметки внутреннего проекта;
    пакет, который еще не начался, это «зарегистрирован»; срок прошел, а нового пакета нет, это «завершено».
    Прежние ручные значения client.status trial и active ничего не означают: вид пакета знает это точнее."""
    from echo_api import service_package as sp

    if status in ("closed", "deleted"):
        return "ended"
    if status == "suspended":
        return "suspended"
    if internal:
        return "internal"
    if plan is None:
        return "registered"
    on = on or sp.today()
    if plan["started_on"] > on.isoformat():
        return "registered"
    if plan["ends_on"] < on.isoformat():
        return "ended"
    return "trial" if plan["kind"] == "trial" else "active"


def publish_state(db: Session, client_id) -> str | None:
    """Состояние публикации статей клиента (`publish_connection.status`); сбой проверки не роняет список."""
    from echo_api import publish_connection as pc  # тяжелый импорт: только когда нужен

    try:
        return pc.status(db, client_id)["state"]
    except Exception:  # noqa: BLE001 - одна строка списка не должна ронять остальные
        db.rollback()
        return None


def _like(text: str) -> str:
    return "%" + text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def _matching(db: Session, q: str) -> list[tuple]:
    """Клиенты, у которых название, адрес сайта или почта владельца содержит q (без учета регистра). Без q все."""
    query = (
        select(Client.id, Client.name, Client.slug, Client.created_at, Client.status, Site.url)
        .outerjoin(Site, Site.client_id == Client.id)
    )
    if not q:
        return db.execute(query).all()
    needle = q.strip().lower()
    pattern = _like(needle)
    # Кандидаты по почте любого участника отбираются в базе, затем остаются только те, у кого q есть в почте
    # владельца, той самой, что показывает список: иначе поиск выдавал бы почты остальных участников (приемка PR 901).
    members = (select(Membership.client_id).join(AppUser, AppUser.id == Membership.user_id)
               .where(func.lower(AppUser.email).like(pattern, escape="\\")))
    rows = db.execute(query.where(or_(func.lower(Client.name).like(pattern, escape="\\"),
                                      func.lower(Site.url).like(pattern, escape="\\"),
                                      Client.id.in_(members)))).all()
    by_email = [r[0] for r in rows
                if needle not in (r[1] or "").lower() and needle not in (r[5] or "").lower()]
    shown = owners(db, by_email) if by_email else {}
    return [r for r in rows
            if r[0] not in by_email or needle in ((shown.get(r[0]) or {}).get("email") or "").lower()]


def _domain(url: str | None) -> str | None:
    if not url:
        return None
    return url.split("://", 1)[-1].split("/", 1)[0].lower().removeprefix("www.")


def problem_of(info: dict) -> bool:
    """Нужно внимание: обязательный источник (Метрика, Вебмастер) требует действия (повторное разрешение, действие
    клиента, техническая ошибка) или публикация сломана. Нет визитов, ожидание первых данных и короткая история не
    проблема; разовая техническая ошибка при недавних числах (`grace`) тоже; необязательные GSC и GA4 (решение 802) флаг
    не ставят, их сбой виден на их значке (решение 946)."""
    src = info["sources"]
    return (any(stage_mod.needs_attention(src[k]) for k in stage_mod.REQUIRED)
            or info.get("publish") == "error")


def _derive(db: Session, base: list[tuple]) -> list[dict]:
    """Производные поля клиентов из строк (id, название, slug, создан, статус, адрес сайта): владелец, тариф, этап,
    источники, публикация, признак проблемы."""
    ids = [r[0] for r in base]
    who = owners(db, ids)
    infos = stage_mod.stages(db, ids, publish_state)
    pack = plans(db, ids)
    internal = set(db.scalars(select(Client.id).where(Client.id.in_(ids), Client.internal.is_(True)))) if ids else set()
    rows = []
    for cid, name, slug, created, status, url in base:
        info = infos[cid]
        owner = who.get(cid)
        rows.append({
            "id": cid, "name": name, "slug": slug, "created_at": created, "client_status": status, "site_url": url,
            "owner": owner, "plan": pack.get(cid), "stage": info["stage"], "sources": info["sources"],
            "publish": info["publish"], "ready": info["ready"], "problem": problem_of(info),
            "last_activity_at": owner["last_activity_at"] if owner else None,
            "internal": cid in internal, "commerce": commerce_of(status, cid in internal, pack.get(cid)),
        })
    return rows


def rows_for(db: Session, client_ids) -> list[dict]:
    """Те же строки для заданных клиентов (карточка берет у них поля списка для действий)."""
    base = db.execute(
        select(Client.id, Client.name, Client.slug, Client.created_at, Client.status, Site.url)
        .outerjoin(Site, Site.client_id == Client.id).where(Client.id.in_(list(client_ids)))).all()
    return _derive(db, base)


def build_rows(db: Session, q: str = "", stage: str | None = None, problem: bool = False, no_email: bool = False,
               sort: str = "created", desc: bool = True) -> tuple[list[dict], dict]:
    """Все подходящие клиенты с производными полями, отфильтрованные и отсортированные, и счетчики этапов по поиску.
    Размер ограничен числом клиентов. Предел: проверка публикации (около 5 запросов) идет у каждого клиента с сайтом
    (решение 926), а не только у страницы; для десятков клиентов терпимо, пакетная проверка в Issue #913."""
    rows = _derive(db, _matching(db, q))
    counts = {k: 0 for k in stage_mod.STAGES}
    for r in rows:
        counts[r["stage"]] += 1
    counts_extra = {"problem": sum(1 for r in rows if r["problem"]),
                    "no_email": sum(1 for r in rows if r["owner"] is None or r["owner"]["email"] is None)}
    if stage:
        rows = [r for r in rows if r["stage"] == stage]
    if problem:
        rows = [r for r in rows if r["problem"]]
    if no_email:
        rows = [r for r in rows if r["owner"] is None or r["owner"]["email"] is None]
    rows = _sorted(rows, sort, desc)
    return rows, {**counts, **counts_extra}


def _key(row: dict, sort: str):
    if sort == "name":
        return (row["name"] or "").lower()
    if sort == "domain":
        return _domain(row["site_url"])
    if sort == "email":
        return (row["owner"] or {}).get("email")
    if sort == "stage":
        return stage_mod.STAGES.index(row["stage"])
    if sort == "activity":
        return row["last_activity_at"]
    return row["created_at"].isoformat()


def _sorted(rows: list[dict], sort: str, desc: bool) -> list[dict]:
    """Нет значения (нет почты, сайта, активности) всегда в конце, при любом направлении: пропуск не наименьшее."""
    have = [r for r in rows if _key(r, sort) is not None]
    none = [r for r in rows if _key(r, sort) is None]
    have.sort(key=lambda r: (_key(r, sort), str(r["id"])), reverse=desc)
    return have + none


def source_titles(db: Session, client_id) -> dict[str, list[dict]]:
    """Подробности карточки: что именно собирается в каждом из четырех источников, без чисел. Статусы берутся из
    `site_health.build` (то же, что видит клиент), у Google числа, период и дата скрыты (решение 110): остается
    состояние и причина."""
    built = {s["key"]: sh.hide_google_numbers(s) for s in sh.build(db, client_id)["sources"]}
    groups = {
        "metrika": ("goals",),
        "webmaster": ("webmaster", "indexing", "search", "diagnostics", "sitemap"),
        "gsc": ("google_search", "google_genai"),
        "ga4": ("google_traffic",),
    }
    out = {}
    for group, keys in groups.items():
        parts = []
        for key in keys:
            s = built.get(key)
            if s is None:
                continue
            numbers = [i for i in s["items"] if i.get("value") is not None]
            parts.append({"key": key, "title": s["title"], "status": s["status"], "reason": s["reason"],
                          "observed_at": s["observed_at"], "have": len(numbers), "total": len(s["items"])})
        out[group] = parts
    return out


def card(db: Session, client: Client) -> dict:
    """Карточка клиента (GET /api/admin/clients/{id}/overview). Группы источников берут состояние из `client_stage`,
    как список, поэтому заголовок карточки и строка списка не расходятся; части групп (`parts`) из `site_health.build`
    несут дату и причину. Публикация: единый статус кабинета клиента (`publish_connection`)."""
    from echo_api import publish_connection as pc

    cid = client.id
    info = stage_mod.stages(db, [cid])[cid]
    site = db.scalar(select(Site).where(Site.client_id == cid))
    try:
        publish = pc.status(db, cid)
    except Exception:  # noqa: BLE001 - карточка живет и без статуса публикации: «нет данных»
        db.rollback()
        publish = None
    stage = stage_mod.stage_of(site is not None, bool(db.scalar(
        select(func.count()).select_from(Connection).where(Connection.client_id == cid))), info["sources"])
    parts = source_titles(db, cid)
    sources = [{"key": k, "state": v["state"], "reason": v["reason"], "checked_at": v["checked_at"],
                "checked": v["checked"], "fresh_visits": v.get("fresh_visits"), "grace": bool(v.get("grace")),
                "parts": parts.get(k, [])}
               for k, v in info["sources"].items()]
    # Где нужно действие: все четыре источника, необязательные тоже (с пометкой на экране), но флаг списка ставят
    # только обязательные (problem_of)
    problems = [{"where": k, "reason": v["reason"], "state": v["state"]}
                for k, v in info["sources"].items() if v["state"] in stage_mod.ATTENTION]
    # Неподключенный блог (action_required) проблемой не считается, как в списке (`problem_of`): это следующий шаг
    # публикации (`next_publish`), а не сбой; сбой доступа (error) остается проблемой (решение 926).
    if publish and publish["state"] == "error":
        problems.append({"where": "publish", "reason": publish.get("fix") or publish.get("reason")})
    if client.publishing_paused_at is not None:
        problems.append({"where": "paused", "reason": client.publishing_paused_role})
    owner = owners(db, [cid]).get(cid)
    pack = plans(db, [cid]).get(cid)
    return {
        "id": str(cid),
        "name": client.name,
        "slug": client.slug,
        "created_at": client.created_at.isoformat(),
        "site": None if site is None else {"url": site.url, "engine": site.engine, "blog_place": site.blog_place},
        "owner": None if owner is None else {k: v for k, v in owner.items() if k != "user_id"},
        "plan": pack,
        "stage": stage,
        "ready": stage_mod.is_ready(stage, publish["state"] if publish else None,
                                    site_off=client.site_off_at is not None),
        "sources": sources,
        "publish": None if publish is None else {
            k: publish.get(k) for k in ("state", "kind", "reason", "fix", "handoff", "blog_place")},
        "problems": problems,
        "next_action": stage_mod.next_action(stage, info["sources"]),
        "next_publish": stage_mod.next_publish(site is not None, publish),
        # ход работы от сайта до вышедших статей и что мешает дальше (поручение 18.12, направление 6): тот же расчет,
        # что у строки cycle в echo-ctl numbers и у экрана «Стратегия»
        "progress": _progress(db, client, info, publish),
    }


def _progress(db: Session, client: Client, info: dict, publish: dict | None) -> dict | None:
    """Сбой хода работы не роняет карточку: «нет данных» (null), остальная карточка видна."""
    from echo_api import client_progress

    try:
        out = client_progress.build(db, client, info=info, publish=publish)
    except Exception:  # noqa: BLE001
        db.rollback()
        return None
    out.pop("codes", None)  # коды для сводки сервера; экрану хватает шагов
    return out
