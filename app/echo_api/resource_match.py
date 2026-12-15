"""Правило «ресурс аналитики подходит к сайту клиента» и «уже привязан к другому проекту» (Issue #494,
docs/CONNECT-AUTO.md раздел 4.2). Одно правило для discover (признак fits) и для сохранения (422 resource_mismatch).

Подходит, если выполнено любое условие:
1. Домен совпадает (имя без www, punycode, host_of): у счетчика Метрики главный адрес или любое зеркало, у ресурса GA4
   адрес любого веб-потока, у сайта Вебмастера адрес сайта, у Search Console gsc_matches.
2. Ресурс найден на самом сайте клиента (site_check.last, проба главной): номер счетчика Метрики; у ресурса GA4
   идентификатор потока G-... из кода главной совпадает с measurementId любого веб-потока ресурса (адрес потока
   при этом не нужен).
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


def _probe_ids(db: Session, client_id, site_url: str | None, block: str, value_ok) -> frozenset[str]:
    """Идентификаторы блока пробы (metrika или ga4), найденные в коде главной. Пусто = нет данных (пробы не было, сайт
    не открылся, проба другого адреса, ничего не найдено): пустой набор ничего не доказывает и не опровергает."""
    wanted = host_of(site_url)
    if not wanted:
        return frozenset()
    view = site_check.last(db, client_id)
    if not isinstance(view, dict) or view.get("status") != "ok" or host_of(view.get("url")) != wanted:
        return frozenset()
    found = view.get("counters" if block == "metrika" else "ga4")
    if not isinstance(found, dict) or found.get("status") != "found":
        return frozenset()
    return frozenset(i for i in found.get("ids") or [] if isinstance(i, str) and value_ok(i))


def probe_counter_ids(db: Session, client_id, site_url: str | None) -> frozenset[str]:
    """Номера счетчиков Метрики, найденные в коде главной последней пробой этого сайта."""
    return _probe_ids(db, client_id, site_url, "metrika", lambda i: True)


def probe_ga4_ids(db: Session, client_id, site_url: str | None) -> frozenset[str]:
    """Идентификаторы потоков GA4 (G-...), найденные в коде главной последней пробой этого сайта."""
    return _probe_ids(db, client_id, site_url, "ga4", lambda i: i.startswith("G-"))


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


def ga4_fits(prop: dict, site_url: str | None, probe_ids=frozenset()) -> bool | None:
    """prop: элемент GoogleApi.ga4_properties {property_id, streams: [{measurement_id, uri}] или None}. probe_ids:
    probe_ga4_ids этого сайта. None: потоки не читались, сверить нечем. Подходит, если адрес любого веб-потока того же
    домена или идентификатор любого потока найден в коде главной (тогда адрес потока не важен, он может быть пустым)."""
    wanted = host_of(site_url)
    if not wanted:
        return False
    streams = prop.get("streams")
    if streams is None:
        return None
    if any(st.get("uri") and host_of(st["uri"]) == wanted for st in streams):
        return True
    return any(st.get("measurement_id") in probe_ids for st in streams if st.get("measurement_id"))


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
