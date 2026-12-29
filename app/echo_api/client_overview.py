"""Список и карточка клиентов для админов: кто клиент, как связаться, что подключено, где проблема, что делать дальше
(раздел «Клиенты», docs/ADMIN.md, раздел 4а). Только чтение, раздел «clients».

Что отдается человеку: почта владельца клиента (подтвержденный кодом адрес, `app_user.email`), способы входа, даты,
тариф из пакета услуги. Нет почты: `email` равен null, это «нет данных», а не пустая строка. Токенов, паролей и секретов
здесь нет. Деньги и оплаты не отдаются: они в схеме finance и в разделе «ДДС и финансы» (экран соединяет их сам, если
раздел открыт админу). Числа Google не отдаются никогда, как и режиму «поддержка» (решение 110): состояние и выбор.
"""
import uuid
from collections.abc import Callable, Set
from datetime import UTC, datetime, timedelta

from sqlalchemy import case, func, or_, select
from sqlalchemy.orm import Session

from echo_api import client_contacts as cc
from echo_api import client_stage as stage_mod
from echo_api import site_health as sh
from echo_api.models import (
    AppUser,
    Article,
    Brief,
    Client,
    Connection,
    Membership,
    Publication,
    ServicePackage,
    Site,
    SiteMetricHistory,
)

SORTS = ("created", "activity", "name", "domain", "stage", "email", "waiting")
VIEWS = ("all", "mine", "stalls")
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
    users = {u.id for _c, _r, _a, u in rows}
    pending = cc.pending_ids(db, users)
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
            # имя владельца: от Яндекс ID; при входе по почте имени нет (часть адреса до @ именем не считается)
            "name": user.display_name if cc.name_known(user) else None,
            "email": user.email,  # подтвержденный адрес или null
            # verified, pending (адрес введен, код не введен), yandex_only (есть почта из Яндекс ID), no_email
            "email_state": cc.email_state(user, user.id in pending),
            "yandex_email": user.yandex_email,  # адрес из Яндекс ID (не способ входа) или null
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
                            "ends_on": last.isoformat(), "days_left": (last - on).days + 1,
                            "awaits_first_article": p.awaits_first_article}
    return out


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


def _like(text: str) -> str:
    return "%" + text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def empty_staff_ids(db: Session) -> set[uuid.UUID]:
    """Проекты, которые создались сотруднику при входе и остались пустыми (Issue #1206): единственный участник
    сотрудник, сайта, тарифа, статуса, контакта и отметки «внутренний» нет. Это не клиенты:
    список их не показывает и не считает."""
    ids = db.scalars(
        select(Client.id).outerjoin(Site, Site.client_id == Client.id).where(
            Site.id.is_(None), Client.status.is_(None), Client.internal.is_(False),
            Client.contact_name.is_(None), Client.contact_email.is_(None), Client.contact_phone.is_(None),
            Client.id.not_in(select(ServicePackage.client_id)))).all()
    return {cid for cid, owner in owners(db, ids).items() if owner["is_staff"] and owner["members"] == 1}


def not_client_ids(db: Session) -> set[uuid.UUID]:
    """Проекты, по которым команде нечего делать: пустые проекты сотрудников, тестовые и убранные в архив.
    С заполненным брифом проект сотрудника не пустой, как и в «Команде» (`team_routes._projects`): очередь о нем
    напоминает."""
    empty = empty_staff_ids(db)
    briefs = db.execute(select(Brief.client_id, Brief.data).where(Brief.client_id.in_(empty)))
    started = {cid for cid, data in briefs if data}
    return (empty - started) | set(db.scalars(select(Client.id).where(Client.test.is_(True)))) | archived_ids(db)


def pays(plan: dict | None) -> bool:
    """Платный тариф назначен и не закончился (в том числе еще не начался)."""
    return plan is not None and plan["kind"] == "paid" and plan["days_left"] > 0


def archived_ids(db: Session) -> set[uuid.UUID]:
    """Проекты в архиве списка «Клиенты». Клиент, у которого после отметки действовал платный тариф, в архиве не
    числится: иначе он пропал бы и из списка, и из оповещений о застое. Тариф закончился, снят или заменен, а клиент
    все в списке: продлить или снова убрать решает человек. Тестовому проекту тариф не мешает."""
    from echo_api import service_package as sp

    marked = {cid: at for cid, at in db.execute(
        select(Client.id, Client.archived_at).where(Client.archived_at.is_not(None))).all() if at}
    paid = db.scalars(select(ServicePackage).join(Client, Client.id == ServicePackage.client_id).where(
        Client.archived_at.is_not(None), Client.test.is_(False), ServicePackage.kind == "paid",
        or_(ServicePackage.closed_at.is_(None), ServicePackage.closed_at > Client.archived_at)))
    # тариф, который ждал первой статьи, действовал до самого закрытия: его срок не начинался
    return set(marked) - {p.client_id for p in paid if p.awaits_first_article
                          or sp.last_day(p) >= marked[p.client_id].astimezone(sp.MSK).date()}


NEW_DAYS = 7


def new_clients(db: Session) -> int:
    """Сколько проектов клиентов создано за последние NEW_DAYS дней: среди владельцев есть не сотрудник, проект не
    внутренний, не тестовый, не в архиве и не закрыт. Правило то же, что у `client_progress._staff_runs`: клиент со
    вторым владельцем-сотрудником остается клиентом. Число стоит в заголовке списка (Issue #1206, замечание 31), от
    поиска не зависит."""
    return db.scalar(
        select(func.count(Client.id.distinct())).join(Membership, Membership.client_id == Client.id)
        .join(AppUser, AppUser.id == Membership.user_id)
        .where(Client.created_at >= datetime.now(UTC) - timedelta(days=NEW_DAYS), Client.internal.is_(False),
               Client.test.is_(False), Client.id.not_in(archived_ids(db)),
               or_(Client.status.is_(None), Client.status.not_in(("closed", "deleted"))),
               Membership.role == "owner", AppUser.platform_role == "client")) or 0


def _matching(db: Session, q: str) -> list[tuple]:
    """Клиенты, у которых название, адрес сайта, почта владельца (подтвержденная или из Яндекс ID), имя владельца или
    контакт клиента (имя, почта, телефон по цифрам) содержит q (без учета регистра). Без q все."""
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
               .where(or_(func.lower(AppUser.email).like(pattern, escape="\\"),
                          func.lower(AppUser.yandex_email).like(pattern, escape="\\"),
                          func.lower(AppUser.display_name).like(pattern, escape="\\"))))
    direct = [func.lower(Client.name).like(pattern, escape="\\"), func.lower(Site.url).like(pattern, escape="\\"),
              func.lower(Client.contact_name).like(pattern, escape="\\"),
              func.lower(Client.contact_email).like(pattern, escape="\\")]
    digits = "".join(c for c in needle if c.isdigit())
    if len(digits) >= 3 and not set(needle) - set("0123456789+-() "):
        direct.append(func.regexp_replace(Client.contact_phone, "[^0-9]", "", "g").like("%" + digits + "%"))
    hit = select(Client.id).outerjoin(Site, Site.client_id == Client.id).where(or_(*direct))
    rows = db.execute(query.where(or_(Client.id.in_(hit), Client.id.in_(members)))).all()
    direct_ids = set(db.scalars(hit).all())
    by_member = [r[0] for r in rows if r[0] not in direct_ids]
    shown = owners(db, by_member) if by_member else {}

    def owner_hit(cid) -> bool:
        o = shown.get(cid) or {}
        return any(needle in (o.get(k) or "").lower() for k in ("email", "yandex_email", "name"))

    return [r for r in rows if r[0] in direct_ids or owner_hit(r[0])]


def _domain(url: str | None) -> str | None:
    if not url:
        return None
    # хост без схемы, пути, логина, порта, точки в конце и www: echo-ai.tech:443 и echo-ai.tech. это тот же сайт
    host = url.split("://", 1)[-1].split("/", 1)[0].split("?", 1)[0].split("#", 1)[0].rsplit("@", 1)[-1]
    if not host.startswith("["):
        host = host.split(":", 1)[0]
    return host.lower().rstrip(".").removeprefix("www.") or None


def duplicates(db: Session, client_ids) -> dict[uuid.UUID, list[uuid.UUID]]:
    """Возможные дубли: другие клиенты с тем же сайтом (имя хоста без www). Только подсказка админу: одна компания может
    законно вести сайт из двух аккаунтов (агентство и владелец), поэтому ничего не объединяется и не скрывается.
    Тестовые, архивные и удаленные проекты не в счет. Свой сайт команды (внутренний проект или общий сайт) дублем не
    бывает: его нарочно ведут под отдельным аккаунтом, второй проект на том же адресе это наш же.
    Сравнение по всем клиентам, а не по странице или поиску: дубль виден, даже если второй клиент не нашелся поиском."""
    from echo_api import team_project  # на уровне модуля был бы цикл

    wanted = set(client_ids)
    if not wanted:
        return {}
    by_host: dict[str, list[uuid.UUID]] = {}
    ours: set[str] = set()
    shared, archived = team_project.configured_id(db), archived_ids(db)
    for cid, url, internal, test, status in db.execute(
            select(Site.client_id, Site.url, Client.internal, Client.test, Client.status)
            .join(Client, Client.id == Site.client_id)).all():
        host = _domain(url)
        if host and (internal or cid == shared):
            ours.add(host)
        if host and not test and status != "deleted" and cid not in archived:
            by_host.setdefault(host, []).append(cid)
    out: dict[uuid.UUID, list[uuid.UUID]] = {}
    for host, ids in by_host.items():
        if len(ids) < 2 or host in ours:
            continue
        for cid in ids:
            if cid in wanted:
                out[cid] = [o for o in ids if o != cid]
    return out


SITE_OFF = "site_off"


def _stopped(sources: dict) -> dict:
    """Источники сайта, который отключил клиент (решение 917): сбор стоит нарочно, чинить нечего. Прежнее состояние
    (давние числа, отклоненный доступ) вернется после включения; не подключенный источник так и остается `off`."""
    return {k: v if v["state"] == "off" else {**v, "state": "paused", "reason": SITE_OFF}
            for k, v in sources.items()}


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
    from echo_api import publish_connection as pc  # тяжелый импорт: только когда нужен

    infos = stage_mod.stages(db, ids, pc.states)
    pack = plans(db, ids)
    dups = duplicates(db, ids)
    marks = {cid: (internal, test, tag, hidden, off) for cid, internal, test, tag, hidden, off in db.execute(
        select(Client.id, Client.internal, Client.test, Client.test_tag, Client.hidden, Client.site_off_at.is_not(None))
        .where(Client.id.in_(ids)))} if ids else {}
    archived = archived_ids(db) if ids else set()
    rows = []
    for cid, name, slug, created, status, url in base:
        info = infos[cid]
        owner, off = who.get(cid), marks[cid][4]
        rows.append({
            "id": cid, "name": name, "slug": slug, "created_at": created, "client_status": status, "site_url": url,
            "owner": owner, "plan": pack.get(cid), "stage": info["stage"],
            "sources": _stopped(info["sources"]) if off else info["sources"],
            "publish": info["publish"], "ready": info["ready"], "problem": not off and problem_of(info),
            "last_activity_at": owner["last_activity_at"] if owner else None,
            "owner_state": owner["email_state"] if owner else cc.OWNER_ABSENT,
            "duplicates": [str(d) for d in dups.get(cid, [])],
            "internal": marks[cid][0], "test": marks[cid][1],
            "test_tag": marks[cid][2] if marks[cid][1] else None, "archived": cid in archived,
            "hidden": marks[cid][3],
            "commerce": commerce_of(status, marks[cid][0], pack.get(cid)),
        })
    return rows


def rows_for(db: Session, client_ids) -> list[dict]:
    """Те же строки для заданных клиентов (карточка берет у них поля списка для действий)."""
    base = db.execute(
        select(Client.id, Client.name, Client.slug, Client.created_at, Client.status, Site.url)
        .outerjoin(Site, Site.client_id == Client.id).where(Client.id.in_(list(client_ids)))).all()
    return _derive(db, base)


def build_rows(db: Session, q: str = "", stage: str | None = None, problem: bool = False, no_email: bool = False,
               sort: str = "created", desc: bool = True, dup: bool = False,
               skip: Set[uuid.UUID] = frozenset(), view: str = "all", mine: Set[uuid.UUID] = frozenset(),
               stalls: dict[uuid.UUID, list[dict]] | None = None,
               visits: Callable[[list[uuid.UUID]], dict[uuid.UUID, int]] | None = None,
               only: Set[uuid.UUID] | None = None) -> tuple[list[dict], dict]:
    """Все подходящие клиенты с производными полями, отфильтрованные и отсортированные, и счетчики.
    view: «Все», «Мои» (`mine`: проекты, где сотрудник состоит), «Что стоит» (`stalls`: остановки по клиентам),
    «Ждем клиента» (`wait`: те из них, где действует клиент), «Тесты» (`tests`: с меткой команды) или
    «Архив» (`archive`): убранное в архив видно только там. visits: чем считать визиты для порядка по ним. Числа
    отборов считаются по поиску, этапы и признаки по поиску внутри выбранного отбора. Тестовые проекты всегда последние.
    Размер ограничен числом клиентов. Проверка публикации (решение 926) идет у каждого клиента с сайтом, но строки
    читаются одним проходом: число запросов от числа клиентов не зависит (publish_connection.states, решение 1263)."""
    stalls = stalls or {}
    found, archived = _matching(db, q), archived_ids(db)
    if only is not None:  # отбор по причине: и строки, и числа на вкладках только по этим клиентам
        found = [r for r in found if r[0] in only]
    test = set(db.scalars(select(Client.id).where(Client.test.is_(True))))
    base = [r for r in found if r[0] not in skip and r[0] not in archived]
    by_view = {"all": base, "mine": [r for r in base if r[0] in mine], "stalls": [r for r in base if r[0] in stalls],
               "wait": [r for r in base if any(x["who"] == "client" for x in stalls.get(r[0], []))],
               "tests": [r for r in base if r[0] in test], "archive": [r for r in found if r[0] in archived]}
    views = {k: len(v) for k, v in by_view.items()}
    rows = _derive(db, by_view[view])
    for r in rows:
        r["stalls"] = stalls.get(r["id"], [])
    counts = {k: 0 for k in stage_mod.STAGES}
    for r in rows:
        counts[r["stage"]] += 1
    counts_extra = {"problem": sum(1 for r in rows if r["problem"]),
                    "no_email": sum(1 for r in rows if r["owner"] is None or r["owner"]["email"] is None),
                    "dup": sum(1 for r in rows if r["duplicates"])}
    if stage:
        rows = [r for r in rows if r["stage"] == stage]
    if problem:
        rows = [r for r in rows if r["problem"]]
    if no_email:
        rows = [r for r in rows if r["owner"] is None or r["owner"]["email"] is None]
    if dup:
        rows = [r for r in rows if r["duplicates"]]
    for r in rows:  # с какого времени ждем: в «Ждем клиента» только его шаги, иначе самая давняя остановка
        r["waiting"] = min((s["since"] for s in r["stalls"] if view != "wait" or s["who"] == "client"), default=None)
    if sort == "visits":
        known = visits([r["id"] for r in rows]) if visits else {}
        for r in rows:
            r["visits"] = known.get(r["id"])
    rows = _sorted(rows, sort, desc)
    rows.sort(key=lambda r: r["test"])
    return rows, {**counts, **counts_extra, "views": views}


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
    if sort == "waiting":
        return row["waiting"]
    if sort == "visits":  # нуль это число, пропуск стоит в конце
        return row["visits"]
    if sort == "plan":  # статей в месяц по тарифу
        return row["plan"] and row["plan"]["articles_per_month"]
    if sort == "lead":  # кто ведет: сотрудник; сайт, который ведет сам клиент, в конце
        owner = row["owner"] or {}
        name = owner.get("name") or (owner.get("email") or "").split("@")[0]
        return name.lower() or None if owner.get("is_staff") else None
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


def compare(db: Session, client_ids) -> list[dict]:
    """Сравнение возможных дублей для решения админа: кто владелец и как входит, когда создан, что подключено, сколько
    дней истории чисел, статей, публикаций, есть ли анкета и тариф. Без адресов и чисел (решение 110): только факты для
    выбора основного клиента. Решение и действия (переименование, отключение сайта, удаление) за людьми, см. решение
    949: здесь ничего не меняется."""
    ids = list(client_ids)
    if not ids:
        return []
    rows = {r["id"]: r for r in rows_for(db, ids)}
    history = dict(db.execute(
        select(SiteMetricHistory.client_id, func.count(func.distinct(SiteMetricHistory.day)))
        .where(SiteMetricHistory.client_id.in_(ids), SiteMetricHistory.grain == "day")
        .group_by(SiteMetricHistory.client_id)).all())
    articles = dict(db.execute(select(Article.client_id, func.count()).where(Article.client_id.in_(ids))
                               .group_by(Article.client_id)).all())
    published = dict(db.execute(select(Publication.client_id, func.count())
                                .where(Publication.client_id.in_(ids), Publication.status == "published")
                                .group_by(Publication.client_id)).all())
    briefs = set(db.scalars(select(Brief.client_id).where(Brief.client_id.in_(ids))).all())
    off = dict(db.execute(select(Client.id, Client.site_off_at).where(Client.id.in_(ids))).all())
    out = []
    for cid in ids:
        r = rows.get(cid)
        if r is None:
            continue
        owner = r["owner"]
        out.append({
            "id": str(cid), "name": r["name"], "slug": r["slug"], "created_at": r["created_at"].isoformat(),
            "owner": None if owner is None else {
                "login_methods": owner["login_methods"], "is_staff": owner["is_staff"],
                "email_state": owner["email_state"], "members": owner["members"],
                "last_activity_at": owner["last_activity_at"]},
            "stage": r["stage"], "sources": {k: v["state"] for k, v in r["sources"].items()},
            "publish": r["publish"], "plan": None if r["plan"] is None else {"title": r["plan"]["title"]},
            "history_days": int(history.get(cid, 0)), "articles": int(articles.get(cid, 0)),
            "published": int(published.get(cid, 0)), "brief": cid in briefs,
            "site_off": off.get(cid) is not None,
        })
    return out


def card(db: Session, client: Client, *, tariffs: bool = False) -> dict:
    """Карточка клиента (GET /api/admin/clients/{id}/overview). Группы источников берут состояние из `client_stage`,
    как список, поэтому заголовок карточки и строка списка не расходятся; части групп (`parts`) из `site_health.build`
    несут дату и причину. Публикация: единый статус кабинета клиента (`publish_connection`).
    tariffs: сотруднику открыты тарифы или оплаты, ему называем и причину остановки из-за них."""
    from echo_api import publish_connection as pc

    cid = client.id
    from echo_api import client_progress as progress  # на уровне модуля был бы цикл

    info = stage_mod.stages(db, [cid])[cid]
    site = db.scalar(select(Site).where(Site.client_id == cid))
    try:
        publish = pc.status(db, cid)
    except Exception:  # noqa: BLE001 - карточка живет и без статуса публикации: «нет данных»
        db.rollback()
        publish = None
    stage = stage_mod.stage_of(site is not None, bool(db.scalar(
        select(func.count()).select_from(Connection).where(Connection.client_id == cid))), info["sources"])
    parts, shown, off = source_titles(db, cid), info["sources"], client.site_off_at is not None
    if off:  # чем закончился последний сбор, сейчас не важно: остаются только полученные числа
        shown = _stopped(shown)
        parts = {k: [p for p in v if p["status"] in ("ok", "stale")] for k, v in parts.items()}
    sources = [{"key": k, "state": v["state"], "reason": v["reason"], "checked_at": v["checked_at"],
                "checked": v["checked"], "fresh_visits": v.get("fresh_visits"), "grace": bool(v.get("grace")),
                "parts": parts.get(k, [])}
               for k, v in shown.items()]
    # Где нужно действие: все четыре источника, необязательные тоже (с пометкой на экране), но флаг списка ставят
    # только обязательные (problem_of)
    problems = [{"where": k, "reason": v["reason"], "state": v["state"]}
                for k, v in shown.items() if v["state"] in stage_mod.ATTENTION]
    # Неподключенный блог (action_required) проблемой не считается, как в списке (`problem_of`): это следующий шаг
    # публикации (`next_publish`), а не сбой; сбой доступа (error) остается проблемой (решение 926).
    if publish and publish["state"] == "error" and not off:
        problems.append({"where": "publish", "reason": publish.get("fix") or publish.get("reason")})
    if client.publishing_paused_at is not None:
        problems.append({"where": "paused", "reason": client.publishing_paused_role})
    owner = owners(db, [cid]).get(cid)
    pack = plans(db, [cid]).get(cid)
    dups = duplicates(db, [cid]).get(cid, [])
    stop = {"code": SITE_OFF, "who": "client"}
    return {
        "id": str(cid),
        "name": client.name,
        "slug": client.slug,
        "created_at": client.created_at.isoformat(),
        "site": None if site is None else {"url": site.url, "engine": site.engine, "blog_place": site.blog_place},
        "owner": None if owner is None else {k: v for k, v in owner.items() if k != "user_id"},
        "owner_state": owner["email_state"] if owner else cc.OWNER_ABSENT,
        "contacts": cc.contacts(client),
        "referred_by": cc.referrer(db, client),
        # возможные дубли по сайту: этот клиент первым, затем остальные (решение 949, только подсказка)
        "duplicates": compare(db, [cid, *dups]) if dups else [],
        "plan": pack,
        "stage": stage,
        "ready": stage_mod.is_ready(stage, publish["state"] if publish else None,
                                    site_off=off),
        "sources": sources,
        "publish": None if publish is None else {
            k: publish.get(k) for k in ("state", "kind", "reason", "fix", "handoff", "blog_place")},
        "problems": problems,
        "next_action": stop if off else stage_mod.next_action(stage, info["sources"], info["setup"]),
        "next_publish": stop if off else progress.staff_publish(
            db, cid, stage_mod.next_publish(site is not None, publish)),
        # ход работы от сайта до вышедших статей и что мешает дальше (поручение 18.12, направление 6): тот же расчет,
        # что у строки cycle в echo-ctl numbers и у экрана «Стратегия»
        "progress": _progress(db, client, info, publish, tariffs),
    }


HOLDS = {
    "payment_required": "Статья готова, согласовывать ее не нужно, но сегодняшний день тарифа не оплачен. "
                        "Оплату отмечают в тарифе клиента: после этого статья встанет в очередь по своей дате "
                        "и объему тарифа.",
    "package_ended": "Статья готова, согласовывать ее не нужно, но срок тарифа закончился. Когда тариф продлят, статья "
                     "встанет в очередь по своей дате и объему.",
}


def _progress(db: Session, client: Client, info: dict, publish: dict | None, tariffs: bool) -> dict | None:
    """Сбой хода работы не роняет карточку: «нет данных» (null), остальная карточка видна."""
    from echo_api import client_progress

    try:
        out = client_progress.build(db, client, info=info, publish=publish)
    except Exception:  # noqa: BLE001
        db.rollback()
        return None
    out.pop("codes", None)  # коды для сводки сервера; экрану хватает шагов
    hold = out.pop("tariff_hold", None)
    if tariffs and hold in HOLDS:
        out["steps"][-1]["text"] = out["steps"][-1]["text"].replace(client_progress.TARIFF_HOLD, HOLDS[hold])
    try:  # с какого времени шаг мешает (client_stall: отсчет с первого расчета, где шаг стал blocked)
        from echo_api import client_stall

        since = client_stall.since_of(db, client.id)
    except Exception:  # noqa: BLE001 - без даты ход работы остается
        db.rollback()
        since = {}
    for s in out["steps"]:
        s["since"] = since.get(s["key"]) if s["state"] == "blocked" else None
    return out
