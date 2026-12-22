"""Тарифы и пакет услуги клиента: оплаченный объем статей и учет по месяцам (Issue #601, B14.5, решение 145 предв.).

Что считается и откуда (docs/SERVICE-CABINET.md, docs/CABINET.md «Пакет услуги»):
- пакет клиента хранит копию условий тарифа на момент назначения (статей в месяц, срок, дата начала по Москве);
  справочник тарифов прошлые месяцы не переписывает;
- счетчики по месяцам в базе НЕ хранятся, они считаются здесь по `article` и `publication` при каждом запросе, поэтому
  не расходятся с фактом. Месяц пакета n это отрезок [start + n-1 мес., start + n мес.), день обрезается по длине
  месяца; событие попадает в месяц по дате по Москве: подготовлена (`article.created_at`), согласована
  (`article.approved_at`), опубликована (`publication.published_at`, канал site, статус published; `awaiting` не вышла);
- решение владельца B14.3: недостающие за месяц статьи переносятся на следующий месяц открыто, остаток на конец срока
  выпускается после срока без доплаты. Обязательство нарастающим итогом: к концу месяца i должно быть вышло
  `opening_balance + i * articles_per_month`; недовыполнение месяца = превышение обязательства над вышедшим
  нарастающим итогом; лишние статьи погашают будущие месяцы;
- «нет данных» это None, не ноль: месяц, который еще не начался, не имеет счетчиков; причина недовыполнения называется
  только из фактов базы, неизвестное не выдумывается.
Деньги в этом модуле не считаются (цен нет); схема finance не используется (доступ к ней только через finance_db).
"""
import calendar
import re
import unicodedata
import uuid
from datetime import date, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from echo_api.models import (
    PACKAGE_EVENT_ACTIONS,
    AccessGrant,
    AppUser,
    Article,
    Client,
    Publication,
    ServicePackage,
    ServicePackageEvent,
    ServicePlan,
    now,
)
from echo_api.page_watch_gate import HOLD_REASON
from echo_api.publishing.base import waits_page
from echo_api.publishing.live import site_target
from echo_api.site_health import MSK

MAX_PRICE_MINOR = 100_000_000_000  # 1 млрд рублей в копейках: больше это ошибка ввода (CHECK в миграции 0092)
KINDS = ("paid", "trial", "free")
NOTE_MAX = 500
MAX_OPENING = 2160  # 60 статей в месяц на 36 месяцев; перенос больше этого не записывается молча, а отклоняется
START_PAST_DAYS = 400  # дата начала не раньше этого срока назад и не позже START_FUTURE_DAYS вперед (ошибка ввода)
START_FUTURE_DAYS = 400
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


class PackageError(Exception):
    def __init__(self, code: str, status: int = 422, **extra):
        super().__init__(code)
        self.code, self.status, self.extra = code, status, extra


def today() -> date:
    return now().astimezone(MSK).date()


def add_months(day: date, months: int) -> date:
    """День через `months` месяцев; если в нужном месяце такого числа нет, последний день месяца (31 января + 1 = 28/29
    февраля). Считается от исходного числа, а не по цепочке, поэтому 31 января + 2 месяца это 31 марта."""
    index = day.year * 12 + day.month - 1 + months
    year, month = divmod(index, 12)
    month += 1
    return date(year, month, min(day.day, calendar.monthrange(year, month)[1]))


def months_covering(started_on: date, last: date) -> int:
    """Сколько месяцев пакета нужно, чтобы покрыть дни от started_on по last включительно (последний месяц целиком,
    решение 945): наименьшее n, при котором add_months(started_on, n) позже last."""
    n = 1
    while add_months(started_on, n) <= last:
        n += 1
    return n


def last_day(pkg: ServicePackage) -> date:
    """Последний день обслуживания: явная дата (пробный период, индивидуальный срок, продление до даты) или конец
    срока тарифа."""
    return pkg.ends_on or add_months(pkg.started_on, pkg.term_months) - timedelta(days=1)


def month_window(started_on: date, n: int) -> tuple[date, date]:
    """Месяц пакета n (с 1): первый день и день после последнего."""
    return add_months(started_on, n - 1), add_months(started_on, n)


def local_day(moment: datetime | None) -> date | None:
    return None if moment is None else moment.astimezone(MSK).date()


# ---- справочник тарифов ------------------------------------------------------------------------------------------


def _title(value) -> str:
    if not isinstance(value, str):
        raise PackageError("bad_title")
    text = " ".join(value.split())
    if not 1 <= len(text) <= 80 or _CONTROL.search(text) or any(
            unicodedata.category(c) in ("Cc", "Cf", "Cs", "Co", "Zl", "Zp") for c in text):
        raise PackageError("bad_title")
    return text


def _int(value, low: int, high: int, code: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise PackageError(code)
    return value


def plan_view(plan: ServicePlan) -> dict:
    return {"id": str(plan.id), "title": plan.title, "articles_per_month": plan.articles_per_month,
            "term_months": plan.term_months, "price_minor": plan.price_minor, "active": plan.active}


def plans(db: Session) -> list[dict]:
    rows = db.scalars(select(ServicePlan).order_by(ServicePlan.active.desc(), ServicePlan.title)).all()
    return [plan_view(p) for p in rows]


def price(value) -> int | None:
    """Цена в месяц в копейках: целое от 1 до 1 млрд рублей или None (не задана). Ноль не цена: бесплатно это вид
    пакета free, а не нулевая цена (решение 945)."""
    if value is None:
        return None
    return _int(value, 1, MAX_PRICE_MINOR, "bad_price")


def create_plan(db: Session, actor, title, articles_per_month, term_months, price_minor=None) -> ServicePlan:
    text = _title(title)
    plan = ServicePlan(title=text, articles_per_month=_int(articles_per_month, 1, 60, "bad_articles"),
                       term_months=_int(term_months, 1, 36, "bad_term"), price_minor=price(price_minor), active=True,
                       created_by=actor.id if actor else None)
    if db.scalar(select(ServicePlan.id).where(ServicePlan.title == text)) is not None:
        raise PackageError("title_taken", 409)
    db.add(plan)
    try:
        db.flush()
    except IntegrityError:  # одновременное создание того же названия: уникальный индекс
        raise PackageError("title_taken", 409) from None
    return plan


def update_plan(db: Session, plan_id, **fields) -> ServicePlan:
    """Правка тарифа: название, условия, active. Назначенные пакеты не меняются (у них своя копия условий)."""
    plan = db.get(ServicePlan, plan_id, with_for_update=True)
    if plan is None:
        raise PackageError("not_found", 404)
    if not fields or all(fields.get(k) is None for k in ("title", "articles_per_month", "term_months", "active")) \
            and "price_minor" not in fields:
        raise PackageError("nothing_to_change")
    if "price_minor" in fields:  # null снимает цену: поле передано явно
        plan.price_minor = price(fields["price_minor"])
    if fields.get("title") is not None:
        text = _title(fields["title"])
        other = db.scalar(select(ServicePlan.id).where(ServicePlan.title == text, ServicePlan.id != plan.id))
        if other is not None:
            raise PackageError("title_taken", 409)
        plan.title = text
    if fields.get("articles_per_month") is not None:
        plan.articles_per_month = _int(fields["articles_per_month"], 1, 60, "bad_articles")
    if fields.get("term_months") is not None:
        plan.term_months = _int(fields["term_months"], 1, 36, "bad_term")
    if fields.get("active") is not None:
        if not isinstance(fields["active"], bool):
            raise PackageError("bad_active")
        plan.active = fields["active"]
    plan.updated_at = now()
    try:
        db.flush()
    except IntegrityError:
        raise PackageError("title_taken", 409) from None
    return plan


# ---- пакет клиента -----------------------------------------------------------------------------------------------


def open_package(db: Session, client_id, lock: bool = False) -> ServicePackage | None:
    q = select(ServicePackage).where(ServicePackage.client_id == client_id, ServicePackage.closed_at.is_(None))
    return db.scalar(q.with_for_update() if lock else q)


def month_cap(db: Session, client_id, on: date | None = None) -> tuple[int | None, str]:
    """Потолок статей в плане месяца (PR #825, З3; решения 134, 145, 827): из тарифа клиента, то есть из открытого и уже
    начавшегося пакета; отличие от тарифа только явным исключением с причиной (`client.strategy_month_override`).
    Второе значение: источник, `override` (исключение сильнее тарифа и действует без пакета), `package` или `none`
    (нет ни исключения, ни начавшегося пакета: потолка нет).
    Исключение, перенесенное миграцией 0077 (`_legacy`), ведет себя как прежнее ручное число: действует, пока нет
    начавшегося пакета, и уступает тарифу, когда пакет начался (порядок решения 145 для него сохранен).
    Прежний столбец `strategy_month_articles` не читается. Перенос недостающих потолок не повышает.
    `on`: день, на который считается (по умолчанию сегодня по Москве; публикатор передает свои сутки, решение 959)."""
    row = db.execute(select(Client.strategy_month_override, Client.strategy_month_override_legacy)
                     .where(Client.id == client_id)).one_or_none()
    pkg = open_package(db, client_id)
    started = pkg is not None and pkg.started_on <= (on or today())  # пакет с будущей датой начала не ограничивает
    if row is not None and row.strategy_month_override is not None:
        if not (row.strategy_month_override_legacy and started):
            return row.strategy_month_override, "override"
    if started:
        return pkg.articles_per_month, "package"
    return None, "none"


def month_cap_view(db: Session, client_id) -> dict:
    """Потолок для экрана админа: действующее значение и источник, тариф (если есть пакет) и исключение с причиной.
    Нет данных это None, не ноль. Тариф отдается и тогда, когда его перекрывает исключение или пакет еще не начался
    (`started` ложь). `override.legacy`: исключение перенесено миграцией; `override.superseded`: тариф уже начался и
    перенесенное число не действует (экран показывает его как устаревшее и предлагает снять)."""
    value, source = month_cap(db, client_id)
    row = db.execute(select(Client.strategy_month_override, Client.strategy_month_override_reason,
                            Client.strategy_month_override_at, Client.strategy_month_override_legacy)
                     .where(Client.id == client_id)).one_or_none()
    pkg = open_package(db, client_id)
    tariff = None
    if pkg is not None:
        tariff = {"title": pkg.plan_title, "articles_per_month": pkg.articles_per_month,
                  "started_on": pkg.started_on.isoformat(), "started": pkg.started_on <= today()}
    override = None
    if row is not None and row.strategy_month_override is not None:
        override = {"articles": row.strategy_month_override, "reason": row.strategy_month_override_reason,
                    "set_at": row.strategy_month_override_at.isoformat() if row.strategy_month_override_at else None,
                    "legacy": bool(row.strategy_month_override_legacy),
                    "superseded": bool(row.strategy_month_override_legacy and tariff and tariff["started"])}
    return {"value": value, "source": source, "tariff": tariff, "override": override}


def work_started_on(db: Session, client_id) -> date | None:
    """Дата начала работы по открытому пакету (начало периода «с начала работы», #602, #604); нет пакета: None."""
    pkg = open_package(db, client_id)
    return pkg.started_on if pkg is not None else None


def _facts(db: Session, client_id, since: date) -> dict:
    """События клиента по статьям с даты `since` (по Москве): списки дат и состояние очереди сейчас. Очередь строится
    по всем статьям клиента, а не только по созданным после `since`: статья, подготовленная до назначения тарифа и
    ждущая согласования, остается причиной. Статья со снятием из main (withdrawn_at) не считается ни подготовленной,
    ни вышедшей: ее нет на сайте."""
    start = datetime.combine(since, datetime.min.time(), tzinfo=MSK)
    arts = db.execute(select(Article.id, Article.created_at, Article.approved_at, Article.status).where(
        Article.client_id == client_id, Article.withdrawn_at.is_(None))).all()
    pubs = db.execute(select(Publication.article_id, Publication.published_at, Publication.status,
                             Publication.needs_human, Publication.target, Publication.last_reason)
                      .join(Article, Article.id == Publication.article_id).where(
        Publication.client_id == client_id, Publication.channel == "site", Article.withdrawn_at.is_(None))).all()
    published = [local_day(p.published_at) for p in pubs if p.status == "published" and p.published_at is not None]
    by_article = {}
    for p in pubs:
        by_article.setdefault(p.article_id, []).append(p)
    pipeline = {"waiting_client": 0, "revision": 0, "awaiting_site_merge": 0, "publish_problem": 0, "queued": 0}
    from echo_api.publishing import service_publication  # модуль читает пакет: импорт в начале файла замкнул бы круг

    automatic = (service_publication.automatic_ids(db, client_id, now())
                 if any(a.status == "in_review" for a in arts) else set())
    for a in arts:
        rows = by_article.get(a.id, [])
        if any(r.status == "published" for r in rows):
            continue
        if a.id in automatic:  # решения клиента не ждет (решение 1277)
            pipeline["queued"] += 1
        elif a.status == "in_review" and any(r.status == "unknown" for r in rows):
            pipeline["publish_problem"] += 1  # после восстановления базы: вышла ли статья, решает сотрудник
        elif a.status == "in_review":
            pipeline["waiting_client"] += 1
        elif a.status == "revision_requested":
            pipeline["revision"] += 1
        elif a.status == "approved":
            # слияние ждет только канал «репозиторий сайта»; запись Тильды в потоке (Issue #807) и статья, переданная
            # в блог на поддомене (Issue #620), ждут страницу: это очередь. PR под запретом новых статей (решение 1344)
            # сольем мы сами: тоже очередь
            if any(r.status == "awaiting" and not waits_page(r.target) and r.last_reason != HOLD_REASON for r in rows):
                pipeline["awaiting_site_merge"] += 1
            elif any(r.status in ("failed", "unknown") or r.needs_human for r in rows):
                pipeline["publish_problem"] += 1
            else:
                pipeline["queued"] += 1
    return {"prepared": [local_day(a.created_at) for a in arts if a.created_at >= start],
            "approved": [local_day(a.approved_at) for a in arts
                         if a.approved_at is not None and a.approved_at >= start],
            "published": [d for d in published if d >= since], "pipeline": pipeline, "any_article": bool(arts)}


def _count(days: list, low: date, high: date | None) -> int:
    return sum(1 for d in days if d >= low and (high is None or d < high))


REASONS = (("waiting_client", "waiting_client_approval"), ("revision", "revision_requested"),
           ("awaiting_site_merge", "waiting_site_merge"),
           ("publish_problem", "publication_problem"), ("queued", "approved_in_queue"))


def _stoppers(db: Session, client_id, queued: int) -> list[str]:
    """Факты, при которых согласованная статья из очереди не выйдет: пауза выпуска и нет площадки для канала site."""
    out = []
    paused = db.execute(select(Client.publishing_paused_at, Client.publishing_paused_role)
                        .where(Client.id == client_id)).one_or_none()
    if paused is not None and paused.publishing_paused_at is not None:  # паузу ставит клиент или команда: слова разные
        out.append("publishing_paused_client" if paused.publishing_paused_role == "client" else "publishing_paused")
    target = site_target(db, client_id) if queued else {"ready": True}
    if not target["ready"]:  # Тильда: учетку на сервере настраиваем мы, клиенту ничего не нужно (решение 813)
        out.append("tilda_setup_pending" if target.get("reason") == "server_pending" else "no_publish_target")
    return out


def view(db: Session, pkg: ServicePackage, at: date | None = None, admin: bool = False) -> dict:
    """Учет пакета по месяцам. Нарастающий итог и перенос см. в описании модуля. `at`: «сегодня» для тестов."""
    at = at or today()
    facts = _facts(db, pkg.client_id, pkg.started_on)
    apm, term, opening = pkg.articles_per_month, pkg.term_months, pkg.opening_balance
    ends_on = add_months(pkg.started_on, term)  # первый день после срока
    months = []
    cum_pub = 0
    behind = False  # есть прошедший месяц с недовыполнением
    for n in range(1, term + 1):
        low, high = month_window(pkg.started_on, n)
        state = "future" if at < low else ("current" if at < high else "past")
        row = {"n": n, "from": low.isoformat(), "to": (high - timedelta(days=1)).isoformat(), "state": state,
               "paid": apm}
        if state == "future":  # перенос еще не известен: он зависит от месяцев, которые не закончились
            row.update(carried_in=None, due=None, prepared=None, approved=None, published=None, shortfall=None,
                       carried_out=None)
        else:
            # к выпуску в месяц: обязательство к концу месяца минус вышедшее до его начала (лишние статьи прошлых
            # месяцев уменьшают его); перенесено из прошлого месяца: то же для конца прошлого месяца
            carried_in = max(0, opening + (n - 1) * apm - cum_pub)
            due = max(0, opening + n * apm - cum_pub)
            pub = _count(facts["published"], low, high)
            cum_pub += pub
            shortfall = max(0, opening + n * apm - cum_pub)
            carried_out = shortfall if state == "past" else None  # текущий месяц еще идет: перенос не итог
            behind = behind or bool(carried_out)
            row.update(carried_in=carried_in, due=due, prepared=_count(facts["prepared"], low, high),
                       approved=_count(facts["approved"], low, high), published=pub, shortfall=shortfall,
                       carried_out=carried_out)
        months.append(row)
    in_term = _count(facts["published"], pkg.started_on, ends_on)
    obligation = opening + term * apm
    after = None
    if at >= ends_on:
        left = max(0, obligation - in_term)
        after = {"from": ends_on.isoformat(), "remaining_at_end": left,
                 "published_after": _count(facts["published"], ends_on, None),
                 "remaining": max(0, left - _count(facts["published"], ends_on, None))}
    owed = max(0, obligation - min(obligation, _count(facts["published"], pkg.started_on, None)))
    started = at >= pkg.started_on
    pipe = facts["pipeline"]
    reasons = []
    if started and owed and (behind or (after is not None and after["remaining"] > 0)):
        reasons = [name for key, name in REASONS if pipe[key] > 0]
        reasons += _stoppers(db, pkg.client_id, pipe["queued"])
        if not facts["any_article"]:  # статей нет вовсе: это тоже факт, рядом с паузой или отсутствием площадки
            reasons.insert(0, "no_articles_prepared")
    return {"package": package_row(pkg, admin), "ends_on": last_day(pkg).isoformat(), "months": months,
            "totals": {"paid": term * apm, "opening_balance": opening, "obligation": obligation,
                       "published": _count(facts["published"], pkg.started_on, None) if started else None,
                       "published_in_term": in_term if started else None, "remaining": owed if started else None},
            "after_term": after, "pipeline": pipe if started else None, "reasons": reasons}


def package_row(pkg: ServicePackage, admin: bool = False) -> dict:
    """Кабинет клиента видит условия и даты; внутренние id пакета и справочника только админ."""
    row = {"title": pkg.plan_title, "articles_per_month": pkg.articles_per_month,
           "term_months": pkg.term_months, "started_on": pkg.started_on.isoformat(),
           "ends_on": last_day(pkg).isoformat(), "kind": pkg.kind,
           "opening_balance": pkg.opening_balance, "closed": pkg.closed_at is not None,
           "closed_reason": pkg.closed_reason}
    if admin:
        row["id"] = str(pkg.id)
        row["plan_id"] = str(pkg.plan_id) if pkg.plan_id else None
    return row


def money_row(pkg: ServicePackage) -> dict:
    """Цена и условия пакета: только для раздела «finance» (решение 945), кабинет клиента их не получает."""
    return {"price_minor": pkg.price_minor, "note": pkg.note}


def client_view(db: Session, client_id, admin: bool = False) -> dict:
    """Ответ клиенту GET /api/package: нет пакета: package null (кабинет пишет «тариф еще не назначен», не ноль)."""
    pkg = open_package(db, client_id)
    if pkg is None:
        return {"package": None, "months": [], "totals": None, "after_term": None, "pipeline": None, "reasons": [],
                "ends_on": None}
    return view(db, pkg, admin=admin)


def admin_view(db: Session, client_id) -> dict:
    """Ответ админу: открытый пакет с учетом, прежние пакеты (история назначений), справочник тарифов."""
    out = client_view(db, client_id, admin=True)
    closed = db.scalars(select(ServicePackage).where(ServicePackage.client_id == client_id,
                                                     ServicePackage.closed_at.is_not(None))
                        .order_by(ServicePackage.started_on.desc(), ServicePackage.created_at.desc())).all()
    out["previous"] = [dict(package_row(p, True), **money_row(p), closed_at=p.closed_at.isoformat()) for p in closed]
    out["plans"] = plans(db)
    pkg = open_package(db, client_id)
    if out.get("package") is not None and pkg is not None:
        out["package"].update(money_row(pkg))
    client = db.get(Client, client_id)
    out["client"] = {"internal": bool(client.internal), "status": client.status,
                     "status_changed_at": client.status_changed_at.isoformat() if client.status_changed_at else None}
    from echo_api import client_invites  # тариф из приглашения ждет активации (решение 945, п. 7)

    out["pending_activation"] = client_invites.pending_view(db, client_id, money=True)
    return out


def remaining_of(db: Session, pkg: ServicePackage, at: date | None = None, until: date | None = None,
                 *, reserve_queue: bool = False, extra_queued: int = 0) -> int:
    """Сколько статей пакету еще должно: обязательство минус вышедшее с его начала и до дня `until` (не включая).
    Нужно при замене: вышедшее с даты начала нового пакета считает уже новый пакет, дважды статья не засчитывается."""
    at = at or today()
    obligation = pkg.opening_balance + pkg.term_months * pkg.articles_per_month
    if at < pkg.started_on:
        return obligation
    facts = _facts(db, pkg.client_id, pkg.started_on)
    done = _count(facts["published"], pkg.started_on, until)
    if reserve_queue:
        # Статья либо вышла на сайте, либо занимает одно место в очереди. Остальные каналы не считаются.
        # extra_queued имитирует прием и снятие в пробном импорте, где транзакция каждого файла откатывается.
        done += max(0, sum(facts["pipeline"].values()) + extra_queued)
    return max(0, obligation - done)


def after_term_slots(db: Session, client_id, on: date, *, extra_queued: int = 0) -> int | None:
    """После проверки допуска к сдаче. Ограничиваем только новые статьи за пределами срока (B14.3)."""
    pkg = open_package(db, client_id)
    if pkg is not None and pkg.kind == "paid" and pkg.started_on <= on <= last_day(pkg):
        return None
    if db.scalar(select(Client.internal).where(Client.id == client_id)):
        return None
    if pkg is None or pkg.kind != "paid" or on < pkg.started_on:
        return 0  # договор снят или заменен после проверки допуска
    return remaining_of(db, pkg, at=on, reserve_queue=True, extra_queued=extra_queued)


_FROM_PLAN = object()  # цена по умолчанию: из тарифа справочника


def _note(value) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise PackageError("bad_note")
    text = " ".join(value.split())
    if len(text) > NOTE_MAX or _CONTROL.search(text) or any(
            unicodedata.category(c) in ("Cc", "Cf", "Cs", "Co", "Zl", "Zp") for c in text):
        raise PackageError("bad_note")
    return text or None


def snapshot(pkg: ServicePackage) -> dict:
    """Условия пакета на момент события истории (решение 945): копия, справочник и пакет потом меняются."""
    return {"title": pkg.plan_title, "kind": pkg.kind, "articles_per_month": pkg.articles_per_month,
            "term_months": pkg.term_months, "started_on": pkg.started_on.isoformat(),
            "ends_on": last_day(pkg).isoformat(), "price_minor": pkg.price_minor,
            "opening_balance": pkg.opening_balance}


def record(db: Session, client_id, action: str, actor=None, pkg: ServicePackage | None = None, reason=None,
           **extra) -> ServicePackageEvent:
    """Строка истории изменений тарифа клиента. Без commit."""
    detail = snapshot(pkg) if pkg is not None else {}
    detail.update(extra)
    row = ServicePackageEvent(client_id=client_id, package_id=pkg.id if pkg is not None else None, action=action,
                              detail=detail, reason=reason, actor_id=actor.id if actor else None)
    db.add(row)
    return row


def _term(started_on: date, plan_term: int, months, ends_on, keep_end: bool = False) -> tuple[int, date | None]:
    """Срок пакета: месяцы тарифа, явное число месяцев или дата последнего дня (решение 945). Возвращает
    (term_months, ends_on или None, если последний день совпадает с концом срока)."""
    if months is not None and ends_on is not None:
        raise PackageError("bad_term")
    if ends_on is not None:
        if not isinstance(ends_on, date) or isinstance(ends_on, datetime) or ends_on < started_on:
            raise PackageError("bad_end")
        if ends_on >= add_months(started_on, 36):  # до цикла months_covering: дата в 9999 году дала бы 500
            raise PackageError("term_too_long")
        term = months_covering(started_on, ends_on)
        if term > 36:
            raise PackageError("term_too_long")
        natural = add_months(started_on, term) - timedelta(days=1)
        # у пробного дата обязательна (ck_service_package_trial_ends): совпадение с концом срока ее не стирает (С5)
        return term, (None if ends_on == natural and not keep_end else ends_on)
    term = plan_term if months is None else _int(months, 1, 36, "bad_term")
    return term, None


def assign(db: Session, client_id, actor, plan_id, started_on, carry_over: bool = True,
           at: date | None = None, *, kind: str = "paid", price_minor=_FROM_PLAN, months=None, ends_on=None,
           note=None, reason=None) -> tuple[ServicePackage, int]:
    """Назначить тариф клиенту (админ, раздел finance). Открытый пакет закрывается как replaced; его остаток переносится
    в opening_balance нового, если carry_over (по умолчанию да: клиент не теряет оплаченное); вышедшее с даты начала
    нового пакета считает новый. Дата начала при замене начавшегося пакета не раньше его начала и не позже сегодняшнего
    дня; пакет, который еще не начался, заменяется любой допустимой датой.
    Решение 945: вид пакета (paid, trial, free), цена в месяц (по умолчанию из тарифа; только у paid), срок месяцами
    или датой последнего дня (пробный период только датой), условия словами. Внутреннему клиенту только free.
    Назначение оплату не подтверждает. Пишет строку истории (assign или replace).
    Возвращает пакет и перенесенное число. Клиент блокируется, чтобы два назначения не создали два открытых пакета."""
    at = at or today()
    client = db.scalar(select(Client).where(Client.id == client_id).with_for_update())
    if client is None:
        raise PackageError("not_found", 404)
    plan = db.get(ServicePlan, plan_id) if isinstance(plan_id, uuid.UUID) else None
    if plan is None:
        raise PackageError("plan_not_found", 404)
    if not plan.active:
        raise PackageError("plan_inactive", 409)
    if not isinstance(started_on, date) or isinstance(started_on, datetime) or not (
            at - timedelta(days=START_PAST_DAYS) <= started_on <= at + timedelta(days=START_FUTURE_DAYS)):
        raise PackageError("bad_start")
    if kind not in KINDS:
        raise PackageError("bad_kind")
    if client.internal and kind != "free":
        raise PackageError("internal_free_only", 409)  # внутренний проект не попадает в выручку (решение 945)
    if kind == "trial" and ends_on is None:
        raise PackageError("trial_needs_end")
    if kind == "paid":
        cost = plan.price_minor if price_minor is _FROM_PLAN else price(price_minor)
    elif price_minor is _FROM_PLAN or price_minor is None:
        cost = None
    else:
        raise PackageError("bad_price")  # у пробного и бесплатного цены нет: это не скидка до нуля
    term, last = _term(started_on, plan.term_months, months, ends_on, keep_end=kind == "trial")
    text_note = _note(note)
    carried = 0
    old = open_package(db, client_id, lock=True)
    if old is not None:
        # дата начала при замене начавшегося пакета: от начала прежнего пакета до сегодня. Позже: статьи между заменой
        # и датой начала не принадлежали бы ни одному пакету; раньше: статьи до начала прежнего пакета уже вычтены из
        # его остатка. Пакет, который еще не начался, статей не считал: его можно заменить любой допустимой датой
        if old.started_on <= at and (started_on > at or started_on < old.started_on):
            raise PackageError("bad_start_replace")
        # остаток пробного и бесплатного в платный не переносится: оплаченный месяц не вырастает за счет подарка
        # (приемка «сломай» PR 945, С2); прочие замены переносят, как раньше
        if carry_over:
            carried = remaining_of(db, old, at, until=started_on)
            if old.kind in ("trial", "free") and kind == "paid":
                # платный остаток, принесенный в пробный раньше, сохраняется (приемка, Н6), подаренный объем нет
                carried = min(carried, old.opening_balance)
            if carried > MAX_OPENING:  # молча обрезать оплаченное нельзя: админ решает сам (без переноса или иначе)
                raise PackageError("carry_too_large")
        old.closed_at, old.closed_reason = now(), "replaced"
        db.flush()  # частичный уникальный индекс: старый закрыт до вставки нового
    pkg = ServicePackage(client_id=client_id, plan_id=plan.id, plan_title=plan.title,
                         articles_per_month=plan.articles_per_month, term_months=term,
                         started_on=started_on, opening_balance=carried, kind=kind, price_minor=cost, ends_on=last,
                         note=text_note, created_by=actor.id if actor else None)
    db.add(pkg)
    db.flush()
    record(db, client_id, "replace" if old is not None else "assign", actor, pkg, reason,
           previous=snapshot(old) if old is not None else None, carried=carried)
    return pkg, carried


def only_plan(db: Session) -> ServicePlan | None:
    """Единственный действующий тариф справочника. Несколько или ни одного: выбирает человек, None."""
    found = list(db.scalars(select(ServicePlan).where(ServicePlan.active.is_(True)).limit(2)))
    return found[0] if len(found) == 1 else None


def _no_auto_plan(db: Session, client: Client) -> str | None:
    """Почему оплата не назначит этому проекту тариф сама, какой бы она ни была. Общее для обещания в форме и записи."""
    from echo_api import domain_moves

    if client.internal:
        return "internal"
    if client.status in ("suspended", "closed", "deleted"):
        return "stopped"
    if domain_moves.unissued_ids(db, client.id):
        return "unissued"
    if db.scalar(select(ServicePackage.id).where(ServicePackage.client_id == client.id).limit(1)) is not None:
        return "has_package"
    if db.scalar(select(AccessGrant.id).where(
            AccessGrant.invited_client_id == client.id, AccessGrant.plan_id.is_not(None),
            AccessGrant.package_applied_at.is_(None)).limit(1)) is not None:
        return "invite"  # условия уже названы в приглашении, своя цена и срок
    return None


def plan_for_first_payment(db: Session, client: Client) -> ServicePlan | None:
    """Чем заполнить форму первой оплаты: тариф, который полная оплата назначит сама. Иначе None, обещать нечего."""
    return only_plan(db) if _no_auto_plan(db, client) is None else None


def assign_by_payment(db: Session, client: Client, actor, *, amount_minor: int, currency: str, start: date,
                      end: date, mismatch: bool = False) -> tuple[ServicePackage | None, str]:
    """Первая оплата проекта назначает единственный тариф сама, второй раз его выбирать не нужно. Только когда оплата
    ровно равна тарифу: период на весь срок и, если у тарифа есть цена, та же сумма в рублях. Иначе тариф назначает
    человек; причина кодом. Запись оплаты от отказа не зависит. mismatch: в связанной операции выписки другая сумма.
    Вызывающий держит блокировку строки клиента."""
    from echo_api import work_access  # work_access сам зовет этот модуль

    refusal = _no_auto_plan(db, client)
    if refusal == "has_package":
        pkg = open_package(db, client.id)
        # пробный, закончившийся, с непокрытым началом или начатый позже этой оплаты (дату исправляли назад, срок
        # пакета остался прежним): об этом надо сказать. Оплата целиком до пакета это ввод истории
        fits = (pkg is not None and pkg.kind == "paid" and not start < pkg.started_on <= end
                and work_access.payment_covers_day(db, pkg, today()))
        return None, "has_package" if fits else "check_package"
    if refusal is not None:
        return None, refusal
    if mismatch:
        return None, "statement"  # что оплачено на самом деле, решает человек
    plan = only_plan(db)
    if plan is None:
        return None, "choose"
    if end != add_months(start, plan.term_months) - timedelta(days=1):
        return None, "period"
    if end < today():
        return None, "past"  # вносят историю: закончившийся тариф только помешал бы следующей оплате
    if currency != "RUB" or (plan.price_minor is not None and amount_minor != plan.price_minor * plan.term_months):
        return None, "amount"
    try:
        with db.begin_nested():
            pkg, _ = assign(db, client.id, actor, plan.id, start, reason="первая оплата")
    except PackageError as exc:
        return None, exc.code
    return pkg, "assigned"


def unpaid_after_void(db: Session, client_id, start: date, end: date) -> bool:
    """Аннулировали оплату за start..end: остался ли открытый платный пакет, часть срока которого она закрывала, а
    остальные оплаты не закрывают. Сам пакет не меняем: снять его или внести верную оплату решает человек."""
    from echo_api.finance.finance_db import covers_service

    pkg = open_package(db, client_id)
    if pkg is None or pkg.kind != "paid" or end < pkg.started_on or start > last_day(pkg):
        return False
    return not covers_service(db, pkg, last_day(pkg), today())


EXTEND_MAX_DAYS = 366  # продление на дни (после приостановки): больше года это ошибка ввода


def extend(db: Session, client_id, actor, *, months=None, until=None, days=None, reason=None,
           at: date | None = None) -> ServicePackage:
    """Продлить открытый пакет (решение 945). На N месяцев: term_months растет на N, объем статей с ним, последний день
    считается от started_on (как у пакета, сразу назначенного на term+N месяцев; явная дата сдвигается на те же
    месяцы с прежним сдвигом от конца срока). На N дней или до даты (компенсация приостановки): двигается только
    последний день, объем статей не меняется (дни после срока тарифа идут на выпуск остатка). Сократить нельзя."""
    pkg = open_package(db, client_id, lock=True)
    if pkg is None:
        raise PackageError("no_package", 404)
    if sum(v is not None for v in (months, until, days)) != 1:
        raise PackageError("bad_extend")
    last = last_day(pkg)
    natural = add_months(pkg.started_on, pkg.term_months) - timedelta(days=1)
    term, explicit = pkg.term_months, pkg.ends_on
    if months is not None:
        term = pkg.term_months + _int(months, 1, 36, "bad_extend")
        if term > 36:
            raise PackageError("term_too_long")
        grown = add_months(pkg.started_on, term) - timedelta(days=1)
        explicit = None if pkg.kind != "trial" and (pkg.ends_on is None or pkg.ends_on == natural) else \
            grown + ((pkg.ends_on or natural) - natural)
        new_last = explicit or grown
    else:
        if days is not None:
            new_last = last + timedelta(days=_int(days, 1, EXTEND_MAX_DAYS, "bad_extend"))
        elif not isinstance(until, date) or isinstance(until, datetime):
            raise PackageError("bad_extend")
        else:
            new_last = until
            if new_last > last and (new_last - last).days > EXTEND_MAX_DAYS:
                raise PackageError("extend_too_long")  # больше года дат за раз: ошибка ввода, а не 500
        explicit = None if new_last == natural and pkg.kind != "trial" else new_last
    if new_last <= last:
        raise PackageError("extend_not_longer")
    if new_last >= add_months(pkg.started_on, 36):  # весь срок не больше 36 месяцев, как у назначения (Н5)
        raise PackageError("term_too_long")
    before = snapshot(pkg)
    pkg.term_months, pkg.ends_on = term, explicit
    db.flush()
    record(db, client_id, "extend", actor, pkg, reason, previous=before)
    return pkg


def end(db: Session, client_id, actor=None, reason=None) -> ServicePackage:
    """Снять тариф (закрыть открытый пакет как ended). Остаток не переносится нигде: это решение админа."""
    pkg = open_package(db, client_id, lock=True)
    if pkg is None:
        raise PackageError("no_package", 404)
    pkg.closed_at, pkg.closed_reason = now(), "ended"
    db.flush()
    record(db, client_id, "end", actor, pkg, reason)
    return pkg


HISTORY_ACTIONS = PACKAGE_EVENT_ACTIONS


def changes(db: Session, client_id, money: bool, limit: int = 100) -> list[dict]:
    """История изменений тарифа клиента, новые выше (решение 945). Без раздела «finance» (money ложь) цены и условия
    словами вырезаются, как и причины."""
    rows = db.execute(select(ServicePackageEvent, AppUser.display_name, AppUser.email, AppUser.yandex_login)
                      .outerjoin(AppUser, AppUser.id == ServicePackageEvent.actor_id)
                      .where(ServicePackageEvent.client_id == client_id)
                      .order_by(ServicePackageEvent.created_at.desc(), ServicePackageEvent.id).limit(limit)).all()
    out = []
    for ev, name, email, login in rows:
        detail = dict(ev.detail or {})
        if not money:
            detail.pop("price_minor", None)
            if isinstance(detail.get("previous"), dict):
                detail["previous"] = {k: v for k, v in detail["previous"].items() if k != "price_minor"}
        out.append({"id": str(ev.id), "action": ev.action, "at": ev.created_at.isoformat(), "detail": detail,
                    "reason": ev.reason if money else None,
                    "actor": (name or login or email) if ev.actor_id else None, "automatic": ev.actor_id is None})
    return out


def history(db: Session, client_id, limit: int = 50, offset: int = 0) -> dict:
    """История выполненных работ: вышедшие на сайт статьи (канал site) от новых к старым, с месяцем пакета, в
    котором статья вышла (по пакету, который действовал на эту дату: от начала до закрытия; после его срока статья
    помечается after_term; нет пакета на эту дату: None)."""
    rows = db.execute(
        select(Article.title, Publication.url, Publication.published_at)
        .join(Article, Article.id == Publication.article_id)
        .where(Publication.client_id == client_id, Publication.channel == "site", Publication.status == "published",
               Publication.published_at.is_not(None), Article.withdrawn_at.is_(None))
        .order_by(Publication.published_at.desc(), Publication.id).limit(limit).offset(offset)).all()
    total = db.scalar(select(func.count()).select_from(Publication).join(Article, Article.id == Publication.article_id)
                      .where(Publication.client_id == client_id, Publication.channel == "site",
                             Publication.status == "published", Publication.published_at.is_not(None),
                             Article.withdrawn_at.is_(None))) or 0
    packages = db.scalars(select(ServicePackage).where(ServicePackage.client_id == client_id)
                          .order_by(ServicePackage.started_on, ServicePackage.created_at)).all()
    items = []
    for title, url, at in rows:
        day = local_day(at)
        cover = None
        for p in packages:
            # пакет покрывает дату от начала и до закрытия (замененный не берет дни после замены); после его срока
            # статья остается за ним как «после срока»: остаток выпускается без доплаты
            closed = local_day(p.closed_at)
            if p.started_on <= day and (closed is None or day <= closed):
                cover = p
        n = None
        if cover is not None:
            n = 1
            while month_window(cover.started_on, n)[1] <= day and n < 10_000:
                n += 1
        items.append({"title": title, "url": url, "published_at": at.isoformat(), "package": cover.plan_title if cover
                      else None, "month": n if cover is not None and n <= cover.term_months else None,
                      "after_term": bool(cover is not None and n > cover.term_months)})
    return {"items": items, "total": total}
