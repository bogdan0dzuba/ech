"""Проект, скрытый от остальных администраторов (Issue #1671): его видит только суперадмин.

Скрывать по списку экранов ненадежно: новый экран забыли бы. Поэтому правило стоит в одном месте. `hide` вызывает общая
проверка входа в админку; после нее каждый запрос чтения в этом обращении сам пропускает и строку клиента, и все строки
с его номером. Чего правило не видит, закрыто на месте: организация и связь в журнале без номера в столбце, а запрос к
самой таблице (`Client.__table__`) в маршрутах сотрудника не нужен.

Для сотрудника такой проект неотличим от несуществующего: 404 по прямому адресу, нет в списках,
поиске, счетчиках и журнале.

Операции банка не пропускаем: без них не сошлись бы остаток и обороты. Там вместо имени клиента `MASK`.

Кабинет клиента открывается не через админку, его закрывает `team_project`. Кто сам состоит в проекте, тот видит его в
своем кабинете и дальше: это его проект, а не чужой.
"""
import html
import re
import uuid
from functools import lru_cache

from fastapi import HTTPException, Request
from sqlalchemy import String, and_, cast, event, func, or_, select, true, type_coerce
from sqlalchemy.orm import Session, aliased, with_loader_criteria

from echo_api.blog import OWN_DOMAIN
from echo_api.database import Base
from echo_api.domain_names import shown_host
from echo_api.models import AppUser, AuditReport, Client, PlatformAuditLog, Site

KEY = "hidden_projects"
MASK = "Скрытый проект"
# execution_options запроса, которому правило не нужно. Проверки «такое уже есть» читают только с ним: скрытый проект
# занимает адрес, предел и оплату наравне с видимым, а отказ его не называет
SEE = {"see_hidden": True}
# операции нужны для остатка; без события связи заявка выглядела бы свободной, поэтому прячем ее целиком (_linked_leads)
KEPT = {"FinTransaction", "SalesEvent"}


def ids(db: Session) -> frozenset[uuid.UUID]:
    """Скрытые проекты. Работает и там, где правило уже включено."""
    return frozenset(db.scalars(select(Client.id).where(Client.hidden.is_(True)).execution_options(**SEE)))


def of(db: Session) -> frozenset[uuid.UUID]:
    """Что скрыто от того, чей это запрос. У суперадмина и у фоновых задач пусто."""
    return db.info.get(KEY, frozenset())


@lru_cache(maxsize=2)
def _owned(name: str) -> tuple:
    """Классы всех таблиц, строки которых принадлежат клиенту: номер клиента в столбце name."""
    return tuple(m.class_ for m in sorted(Base.registry.mappers, key=lambda m: m.class_.__name__)
                 if m.class_.__name__ not in KEPT and name in m.columns)


def _linked_leads(gone: list):
    """Заявки, которые сотрудник связал с этими проектами: номера проекта в самой заявке нет, он в последнем событии."""
    from echo_api.sales import SalesEvent  # на уровне модуля был бы цикл

    event, later = aliased(SalesEvent), aliased(SalesEvent)
    last = select(func.max(later.id)).where(later.report_id == event.report_id).scalar_subquery()
    return select(event.report_id).where(event.client_id.in_(gone), event.id == last)


def _criteria(hidden: frozenset) -> list:
    """Условия задают функции: им передают и псевдоним таблицы, готовое выражение ссылалось бы на саму таблицу."""
    gone = sorted(hidden)
    rules = [((Client,), lambda cls: cls.id.not_in(gone)),
             ((AuditReport,), lambda cls: cls.id.not_in(_linked_leads(gone)))]
    rules += [(_owned("client_id"), lambda cls: or_(cls.client_id.is_(None), cls.client_id.not_in(gone))),
              (_owned("invited_client_id"),
               lambda cls: or_(cls.invited_client_id.is_(None), cls.invited_client_id.not_in(gone)))]
    return [with_loader_criteria(cls, rule, include_aliases=True) for classes, rule in rules for cls in classes]


@event.listens_for(Session, "do_orm_execute")
def _skip(state) -> None:
    hidden = state.session.info.get(KEY)
    if hidden and state.is_select and not state.execution_options.get("see_hidden"):
        state.statement = state.statement.options(*state.session.info[KEY + "_criteria"])


def number(raw) -> uuid.UUID | None:
    """Номер в любой записи, которую понимает и маршрут: со скобками, без дефисов, с приставкой urn:uuid."""
    try:
        return uuid.UUID(str(raw).strip())
    except ValueError:
        return None


def hide(db: Session, request: Request, user: AppUser) -> None:
    """Включить правило для обращения сотрудника. Номер скрытого проекта в адресе или в фильтре: 404 до маршрута."""
    if user.platform_role == "super_admin":
        return
    hidden = ids(db)
    if not hidden:
        return
    db.info[KEY], db.info[KEY + "_criteria"] = hidden, _criteria(hidden)
    if any(number(v) in hidden for v in (*request.path_params.values(), *request.query_params.values())):
        raise HTTPException(404, "not_found")


def names(db: Session) -> dict[uuid.UUID, str]:
    """Чем заменить название скрытого проекта в операциях банка."""
    return dict.fromkeys(of(db), MASK)


def outside(db: Session, user: AppUser):
    """Условие для запросов кабинета: проект не скрыт от этого человека."""
    return Client.hidden.is_(False) if user.platform_role != "super_admin" else true()


def unnamed_in_log(db: Session):
    """Условие журнала платформы: запись не о скрытом проекте. Номер проекта бывает в object_id и в подробностях."""
    return and_(true(), *(PlatformAuditLog.object_id != str(cid) for cid in of(db)),
                *(cast(PlatformAuditLog.detail, String).not_like(f"%{cid}%") for cid in of(db)))


def masker(db: Session):
    """Замена имени папки, названия и адреса скрытых проектов в тексте для общего чата команды."""
    names, kept = set(), {"echo ai", OWN_DOMAIN}
    typed = type_coerce(Client.name, String).label("typed")  # как введено: адрес мог уйти в текст и так
    for hidden, slug, name, raw, url in db.execute(select(
            Client.hidden, Client.slug, Client.name, typed, Site.url).outerjoin(
            Site, Site.client_id == Client.id).execution_options(**SEE)):
        host = re.sub(r"^https?://(www\.)?|[/:?#].*$", "", url or "")
        forms = {n.casefold() for n in (slug, name, raw, host, host and shown_host(host)) if n and len(n) > 2}
        if hidden:
            names |= forms
        else:
            kept |= forms  # так зовут и видимого клиента: сообщение о нем должно остаться понятным
    names = {form for n in names - kept for form in (n, html.escape(n, quote=True))}
    if not names:
        return lambda text: text
    longest = sorted(names, key=len, reverse=True)
    # папка «shop» не часть чужого адреса shop.com
    # ссылка в карточку клиента имени не раскрывает, а папка «admin» или «search» испортила бы ее путь
    link = r"(https://[\w.-]+/admin/clients/[0-9a-f-]{36}(?:/[a-z]+)?)"
    found = re.compile("|".join([link, *(rf"(?<![\w-]){re.escape(n)}(?![\w-]|\.\w)" for n in longest)]), re.I)
    return lambda text: found.sub(lambda m: m[1] or MASK.lower(), text)
