"""Проект, скрытый от остальных администраторов (Issue #1671): его видит только суперадмин.

Скрывать по списку экранов ненадежно: новый экран забыли бы. Поэтому правило стоит в одном месте. `hide` вызывает общая
проверка входа в админку; после нее каждый запрос к базе в этом обращении сам пропускает и строку клиента, и все строки,
которые ему принадлежат. Для сотрудника такой проект неотличим от несуществующего: 404 по прямому адресу, нет в списках,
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
from sqlalchemy import String, and_, cast, event, or_, select, true
from sqlalchemy.orm import Session, with_loader_criteria

from echo_api.database import Base
from echo_api.domain_names import display_domain
from echo_api.models import AppUser, Client, PlatformAuditLog, Site

KEY = "hidden_projects"
MASK = "Скрытый проект"
SEE = {"see_hidden": True}  # execution_options запроса, которому правило не нужно
KEPT = {"FinTransaction"}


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


def _criteria(hidden: frozenset) -> list:
    """Условия задают функции: им передают и псевдоним таблицы, готовое выражение ссылалось бы на саму таблицу."""
    gone = sorted(hidden)
    rules = [((Client,), lambda cls: cls.id.not_in(gone))]
    rules += [(_owned("client_id"), lambda cls: or_(cls.client_id.is_(None), cls.client_id.not_in(gone))),
              (_owned("invited_client_id"),
               lambda cls: or_(cls.invited_client_id.is_(None), cls.invited_client_id.not_in(gone)))]
    return [with_loader_criteria(cls, rule, include_aliases=True) for classes, rule in rules for cls in classes]


@event.listens_for(Session, "do_orm_execute")
def _skip(state) -> None:
    hidden = state.session.info.get(KEY)
    if hidden and state.is_select and not state.execution_options.get("see_hidden"):
        state.statement = state.statement.options(*state.session.info[KEY + "_criteria"])


def hide(db: Session, request: Request, user: AppUser) -> None:
    """Включить правило для обращения сотрудника. Номер скрытого проекта в адресе или в фильтре: 404 до маршрута."""
    if user.platform_role == "super_admin":
        return
    hidden = ids(db)
    if not hidden:
        return
    db.info[KEY], db.info[KEY + "_criteria"] = hidden, _criteria(hidden)
    named = {str(v).strip().lower() for v in (*request.path_params.values(), *request.query_params.values())}
    if named & {form for cid in hidden for form in (str(cid), cid.hex)}:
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
    names = set()
    for slug, name, url in db.execute(select(Client.slug, Client.name, Site.url).outerjoin(
            Site, Site.client_id == Client.id).where(Client.hidden.is_(True)).execution_options(**SEE)):
        host = re.sub(r"^https?://(www\.)?|[/:?#].*$", "", url or "")
        names |= {form for n in (slug, name, host, host and display_domain(host)) if n and len(n) > 2
                  for form in (n, html.escape(n, quote=True))}
    if not names:
        return lambda text: text
    longest = sorted(names, key=len, reverse=True)
    found = re.compile("|".join(rf"(?<![\w-]){re.escape(n)}(?![\w-])" for n in longest), re.I)
    return lambda text: found.sub(MASK.lower(), text)
