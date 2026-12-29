"""Правило «ресурс аналитики подходит к сайту клиента» и «уже привязан к другому проекту» (Issue #494,
docs/CONNECT-AUTO.md раздел 4.2). Одно правило для discover (признак fits) и для сохранения (422 resource_mismatch).

Подходит, если выполнено любое условие:
1. Домен совпадает (имя без www, punycode, host_of): у счетчика Метрики главный адрес или любое зеркало, у ресурса GA4
   адрес любого веб-потока, у сайта Вебмастера адрес сайта, у Search Console gsc_matches.
2. Ресурс найден на самом сайте клиента (site_check.last, проба главной): номер счетчика Метрики; у ресурса GA4
   идентификатор потока G-... из кода главной совпадает с measurementId любого веб-потока ресурса (адрес потока
   при этом не нужен).
3. Счетчик Метрики по данным (visits_here): не меньше половины визитов людей за DATA_DAYS дней начались на этом сайте
   (код стоит через менеджер тегов, а в настройках счетчика другой адрес). Только подсказка: в discover это by_data при
   fits=False, сами такой счетчик не выбираем, человек подтверждает его выбором, сохранение сверяет заново.
Нет данных пробы, сайт не открылся или проба относится к другому адресу: это не доказательство ни «за», ни «против»,
решает только домен. У GA4 потоки могли не прочитаться (streams None): ответ None («нет данных»), не False.

Проекты других аккаунтов не читаются вовсе: список проектов берется только из членств этого человека
(projects.memberships), так что ответ клиента A не может содержать проект клиента B.
"""
import time
from datetime import timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from echo_api import projects, site_check
from echo_api.google_api import gsc_matches
from echo_api.models import AppUser, AuditLog, Site, now
from echo_api.yandex_api import METRIKA_NO_ROBOTS, ApiError, host_of

MSK = ZoneInfo("Europe/Moscow")
DATA_DAYS = 28  # за сколько дней смотрим визиты счетчика
DATA_HOSTS = 10  # адресов в отчете: свой с половиной визитов стоит среди первых
DATA_LOOKUPS = 20  # счетчиков, чьи визиты читаем за один поиск
DATA_BUDGET = 10.0  # секунд на эти чтения; начатый запрос не обрываем

# записи журнала о выборе GA4 человеком (#1046): по последней из них видно, отказывался ли он сам
GA4_DECLINED, GA4_CHOSEN = "google.ga4_declined", "google.ga4_chosen"


def ga4_declined(db: Session, client_id) -> bool:
    """Человек снял выбор GA4 или сохранил «Не выбирать» и с тех пор не выбирал: сами ресурс не подставляем и не
    сохраняем. Стирание выбора системой (отключение Google, смена домена) отказом не считается."""
    last = db.scalar(select(AuditLog.action).where(
        AuditLog.client_id == client_id, AuditLog.action.in_((GA4_DECLINED, GA4_CHOSEN))
    ).order_by(AuditLog.id.desc()).limit(1))
    return last == GA4_DECLINED


def _probe_ids(db: Session, client_id, site_url: str | None, block: str, value_ok, running=False) -> frozenset[str]:
    """Идентификаторы блока пробы (metrika или ga4), найденные в коде главной. Пусто = нет данных (пробы не было, сайт
    не открылся, проба другого адреса, ничего не найдено): пустой набор ничего не доказывает и не опровергает.
    running: только из работающего кода. Номер в выключенной вставке о принадлежности сайту не говорит (отчет #1206):
    выбрать такой счетчик может человек, а сами мы его не берем и связь аккаунта с сайтом им не доказываем."""
    wanted = host_of(site_url)
    if not wanted:
        return frozenset()
    return _view_ids(site_check.last(db, client_id), wanted, block, value_ok, running)


def _view_ids(view, wanted, block, value_ok, running) -> frozenset[str]:
    if not isinstance(view, dict) or view.get("status") != "ok" or host_of(view.get("url")) != wanted:
        return frozenset()
    found = view.get("counters" if block == "metrika" else "ga4")
    if not isinstance(found, dict) or found.get("status") != "found":
        return frozenset()
    asleep = found.get("inactive") or [] if running else []
    return frozenset(i for i in found.get("ids") or [] if isinstance(i, str) and value_ok(i) and i not in asleep)


def _is_ga4(value: str) -> bool:
    return value.startswith("G-")


def probe_counter_ids(db: Session, client_id, site_url: str | None, running=False) -> frozenset[str]:
    """Номера счетчиков Метрики, найденные в коде главной последней пробой этого сайта."""
    return _probe_ids(db, client_id, site_url, "metrika", lambda i: True, running)


def probe_ga4_ids(db: Session, client_id, site_url: str | None, running=False) -> frozenset[str]:
    """Идентификаторы потоков GA4 (G-...), найденные в коде главной последней пробой этого сайта."""
    return _probe_ids(db, client_id, site_url, "ga4", _is_ga4, running)


def view_ga4_ids(view: dict | None, site_url: str | None) -> frozenset[str]:
    """Коды GA4, работающие на сайте, по готовому результату пробы (сводка читает пробы всех сайтов одним запросом)."""
    wanted = host_of(site_url)
    return _view_ids(view, wanted, "ga4", _is_ga4, True) if wanted else frozenset()


def counter_fits(counter: dict, site_url: str | None, probe_ids=frozenset()) -> bool:
    """counter: элемент YandexApi.metrika_counters {id, site, mirrors?}. probe_ids: probe_counter_ids этого сайта."""
    wanted = host_of(site_url)
    if not wanted:
        return False
    if any(host_of(s) == wanted for s in (counter.get("site"), *(counter.get("mirrors") or ())) if s):
        return True
    return str(counter.get("id")) in probe_ids


def visits_here(api, token, counter_id: int, site_url: str | None) -> bool:
    """Не меньше половины визитов людей счетчика за DATA_DAYS дней начались на этом сайте. Половина, а не «хоть один»:
    визиты с чужим адресом бывают подделаны, а числа общего счетчика нескольких сайтов были бы не про этот сайт.
    Метрика не ответила: ApiError, это не «нет»."""
    wanted = host_of(site_url)
    if not wanted:
        return False
    today = now().astimezone(MSK).date()
    got = api.metrika_table(token, counter_id, ["ym:s:startURLDomain"], ["ym:s:visits"],
                            today - timedelta(days=DATA_DAYS - 1), today, METRIKA_NO_ROBOTS, limit=DATA_HOSTS,
                            sort="visits")
    rows = [(host_of(r["dims"][0]["name"] or r["dims"][0]["id"]), r["values"][0] or 0) for r in got["rows"]]
    total = max((got["totals"] or [0])[0] or 0, sum(n for _, n in rows))
    ours = sum(n for host, n in rows if host == wanted)
    return ours > 0 and ours * 2 >= total


def by_visits(api, token, ids: list[str], site_url: str | None) -> dict[str, bool | None]:
    """visits_here для нескольких счетчиков. None: Метрика не ответила или до счетчика не дошли (DATA_LOOKUPS,
    DATA_BUDGET), token None (доступ за это время отказал): про такой ничего не утверждаем."""
    out: dict[str, bool | None] = dict.fromkeys(ids)
    if token is None:
        return out
    until = time.monotonic() + DATA_BUDGET
    for one in ids[:DATA_LOOKUPS]:
        if time.monotonic() > until:
            break
        try:
            out[one] = visits_here(api, token, int(one), site_url)
        except ApiError as e:
            if e.code in ("unavailable", "rate_limited"):  # 403 на один счетчик про остальные не говорит
                break
    return out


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


def other_projects(db: Session, user: AppUser, client_id) -> dict[str, dict[str, list[tuple]]]:
    """Счетчики и ресурсы GA4, уже выбранные в других проектах этого человека (не в текущем): {"metrika": {номер:
    [(id проекта, название, адрес сайта), ...]}, "ga4": {номер ресурса: [...]}}, проекты от самого старого к новому.
    Учитываются только проекты, где человек владелец: участник не может освободить ресурс, значит, и блокировать им
    выбор нельзя (изменить сайт проекта может только владелец, api_routes.owner). Занят ли ресурс на самом деле,
    решают counter_holder и ga4_holder: выбор, который к сайту того проекта не относится, не блокирует."""
    names = {c.id: c.name for c, role in projects.memberships(db, user) if c.id != client_id and role == "owner"}
    out: dict[str, dict[str, list[tuple]]] = {"metrika": {}, "ga4": {}}
    if not names:
        return out
    order = {cid: i for i, cid in enumerate(names)}  # memberships отдает от старого проекта к новому
    rows = db.execute(
        select(Site.client_id, Site.url, Site.metrika_counter_id, Site.ga4_property_id)
        .where(Site.client_id.in_(list(names)))
    ).all()
    for cid, url, counter, prop in sorted(rows, key=lambda r: order[r[0]]):
        holder = (cid, names[cid], url)
        if counter is not None:
            out["metrika"].setdefault(str(counter), []).append(holder)
        if prop:
            out["ga4"].setdefault(prop, []).append(holder)
    return out


def counter_holder(db: Session, others: dict, counter: dict) -> dict | None:
    """Другой проект аккаунта, который действительно занимает счетчик: {"name": название} самого старого из них или
    None. counter: элемент YandexApi.metrika_counters {id, site, mirrors?}. Занимает только проект, к сайту которого
    счетчик подходит (counter_fits: домен, зеркало или номер в коде его главной). Выбор, сохраненный в проекте другого
    сайта (до правила #494 счетчик не сверялся, Лида и Echo AI 17.12.2026), остается там устаревшим и проект, к сайту
    которого счетчик относится, не блокирует (решение 814). Счетчик, подошедший только по визитам (by_data), занимает
    любой проект, где он выбран: доказательство слабое, чужой выбор оно не отменяет."""
    for cid, name, url in others["metrika"].get(str(counter.get("id")), ()):
        if counter.get("by_data") or counter_fits(counter, url, probe_counter_ids(db, cid, url)):
            return {"name": name}
    return None


def ga4_holder(db: Session, others: dict, prop: dict) -> dict | None:
    """То же для ресурса GA4 (prop: элемент GoogleApi.ga4_properties). Потоки не читались (ga4_fits None): сверить
    нечем, ресурс считается занятым, как до решения 814 (нет данных не освобождает)."""
    for cid, name, url in others["ga4"].get(prop.get("property_id"), ()):
        if ga4_fits(prop, url, probe_ga4_ids(db, cid, url)) is not False:
            return {"name": name}
    return None
