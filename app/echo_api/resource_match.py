"""Правило «ресурс аналитики подходит к сайту клиента» и «уже привязан к другому проекту» (Issue #494,
docs/CONNECT-AUTO.md раздел 4.2). Одно правило для discover (признак fits) и для сохранения (422 resource_mismatch).

Подходит, если выполнено любое условие:
1. Домен совпадает (имя без www, punycode, host_of): у счетчика Метрики главный адрес или любое зеркало, у ресурса GA4
   адрес любого веб-потока, у сайта Вебмастера адрес сайта, у Search Console gsc_matches.
2. Номер счетчика Метрики найден пробой в коде главной (site_check.last). Идентификатор потока GA4 (G-...) в коде
   главной пока не ищется (PR #344 не влит): точка расширения в ga4_fits.
Нет данных пробы, сайт не открылся или проба относится к другому адресу: это не доказательство ни «за», ни «против»,
решает только домен. У GA4 потоки могли не прочитаться (streams None): ответ None («нет данных»), не False.

Проекты других аккаунтов не читаются вовсе: список проектов берется только из членств этого человека
(projects.memberships), так что ответ клиента A не может содержать проект клиента B.
"""
from sqlalchemy import select
from sqlalchemy.orm import Session

from echo_api import projects, site_check
from echo_api.google_api import gsc_matches
from echo_api.models import AppUser, Site
from echo_api.yandex_api import host_of


def probe_counter_ids(db: Session, client_id, site_url: str | None) -> frozenset[str]:
    """Номера счетчиков, найденные в коде главной последней пробой этого сайта. Пусто = нет данных (пробы не было, сайт
    не открылся, проба другого адреса, счетчика в коде нет): пустой набор ничего не доказывает и не опровергает."""
    wanted = host_of(site_url)
    if not wanted:
        return frozenset()
    view = site_check.last(db, client_id)
    if not isinstance(view, dict) or view.get("status") != "ok" or host_of(view.get("url")) != wanted:
        return frozenset()
    counters = view.get("counters")
    if not isinstance(counters, dict) or counters.get("status") != "found":
        return frozenset()
    return frozenset(i for i in counters.get("ids") or [] if isinstance(i, str))


def counter_fits(counter: dict, site_url: str | None, probe_ids=frozenset()) -> bool:
    """counter: элемент YandexApi.metrika_counters {id, site, mirrors?}. probe_ids: probe_counter_ids этого сайта."""
    wanted = host_of(site_url)
    if not wanted:
        return False
    if any(host_of(s) == wanted for s in (counter.get("site"), *(counter.get("mirrors") or ())) if s):
        return True
    return str(counter.get("id")) in probe_ids


def webmaster_fits(host: dict, site_url: str | None) -> bool:
    wanted = host_of(site_url)
    return bool(wanted) and host_of(host.get("url")) == wanted


def gsc_fits(site: dict, site_url: str | None) -> bool:
    """Без требования «подтвержден»: это про принадлежность, а выбор (suggested) просит еще и подтверждение."""
    return bool(site_url) and gsc_matches(site.get("site_url"), site_url)


def ga4_fits(prop: dict, site_url: str | None) -> bool | None:
    """prop: элемент GoogleApi.ga4_properties {property_id, streams}. None: потоки не читались, сверить нечем.
    Точка расширения: идентификатор потока G-... в коде главной (после слияния PR #344) станет вторым условием
    рядом с доменом; пока доказательство только домен веб-потока."""
    wanted = host_of(site_url)
    if not wanted:
        return False
    streams = prop.get("streams")
    if streams is None:
        return None
    return any(host_of(st.get("uri")) == wanted for st in streams if st.get("uri"))


def other_projects(db: Session, user: AppUser, client_id) -> dict[str, dict[str, str]]:
    """Счетчики и ресурсы GA4, уже выбранные в других проектах этого человека (не в текущем): {"metrika": {номер:
    название проекта}, "ga4": {номер ресурса: название}}. Если ресурс в нескольких, берется самый старый проект.
    Учитываются только проекты, где человек владелец: участник не может освободить ресурс, значит, и блокировать им
    выбор нельзя (изменить сайт проекта может только владелец, api_routes.owner)."""
    names = {c.id: c.name for c, role in projects.memberships(db, user) if c.id != client_id and role == "owner"}
    out: dict[str, dict[str, str]] = {"metrika": {}, "ga4": {}}
    if not names:
        return out
    order = {cid: i for i, cid in enumerate(names)}  # memberships отдает от старого проекта к новому
    rows = db.execute(
        select(Site.client_id, Site.metrika_counter_id, Site.ga4_property_id).where(Site.client_id.in_(list(names)))
    ).all()
    for cid, counter, prop in sorted(rows, key=lambda r: order[r[0]]):
        if counter is not None:
            out["metrika"].setdefault(str(counter), names[cid])
        if prop:
            out["ga4"].setdefault(prop, names[cid])
    return out


def in_other(found: dict[str, str], key) -> dict | None:
    """Вид признака для ответа discover: {"name": название проекта} или None."""
    name = found.get(str(key))
    return None if name is None else {"name": name}
