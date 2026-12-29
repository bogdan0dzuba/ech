"""Исходный срез показателей сайта клиента до первой публикации (Issue #377, решение 85, замечание A-SEO-01).

Зачем. Страница «Здоровье сайта» (site_health) держит одну строку на клиента и источник и заменяет ее новыми числами:
историю из нее не восстановить. Если поставщик не отдаст прежние данные или сменятся счетчик, цель, страница, первое
сравнение «до и после» не воспроизвести. Срез это отдельное хранилище только на добавление (триггеры в базе, миграция
0032), оно не заменяет проекцию и не зависит от недельного отчета (#318).

Что в срезе. Наблюдения (site_baseline_item): источник из каталога site_health.SOURCES, поставщик, объект, период (у
показов и целей), регион, запрос, устройство, способ получения, версия цели (у целей), дата снятия. Недоступность
фиксируется тоже наблюдением со статусом unavailable и кодом причины: «нет данных» это запись, а не пустое место и не
ноль. Контрольная страница (не меняем ее, чтобы сравнивать) либо код причины, почему ее нет.

Правила (docs/AGENTS.md «Честность»):
- числа проверяет тот же каталог, что и «Здоровье сайта» (диапазоны, согласованность, период, время с поясом);
- печать ставится, когда по каждому источнику есть наблюдение (число или недоступность) и задана контрольная страница
  или причина; после печати срез неизменен, а печать после первого изменения сайта нашей стороной невозможна;
- первая публикация на сайт без запечатанного среза не идет (gate, его вызывает публикатор под блокировкой клиента);
  клиент переехал на другой домен: там все заново, статьи считаются по адресу, на который ушли (Issue #401);
- перед первой публикацией срез снимает и печатает система (auto_seal, решение 1313), если человек его не начал: числа
  копируются из проекции, остальное записывается как «нет данных» с причиной; чисел подключенных источников ждем WAIT;
- в срез не пишутся токены, ответы поставщиков и персональные данные: только числа и закрытые списки.
"""
import hashlib
import re
import uuid
from datetime import datetime, timedelta
from typing import NamedTuple
from urllib.parse import urlsplit

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from echo_api import site_health as sh
from echo_api.models import (
    Article,
    AuditLog,
    Client,
    Publication,
    Site,
    SiteBaseline,
    SiteBaselineItem,
    SiteMetric,
    now,
)
from echo_api.publishing import content

REQUIRED_SOURCES = ("indexing", "search", "goals", "speed")  # по каждому нужно наблюдение или недоступность
# поставщик: какие источники каталога он может дать
ORIGINS = {
    "yandex_webmaster": {"title": "Яндекс Вебмастер", "sources": ("indexing", "search")},
    "yandex_metrika": {"title": "Яндекс Метрика", "sources": ("goals",)},
    # Issue #502 (решение владельца 15.12.2026): числа Search Console и GA4 в неизменяемый срез вручную не пишутся
    # (после «Отключить Google» их нельзя стереть, а данные Google клиента стираются). Строки google_search_console и
    # google_ga4, записанные до этого решения, остаются в срезе (таблица только для добавления) и читаются как раньше
    "pagespeed": {"title": "Google PageSpeed Insights", "sources": ("speed",)},
}
# источник каталога по умолчанию для поставщика при копировании проекции
PROJECTION_ORIGIN = {"indexing": "yandex_webmaster", "search": "yandex_webmaster", "goals": "yandex_metrika",
                     "speed": "pagespeed"}
METHODS = ("api", "projection", "export", "manual")
DEVICES = ("all", "mobile", "desktop")
# почему данных нет (закрытый список, без свободного текста: туда могли бы попасть персональные данные)
REASONS = {
    "not_connected": "Поставщик не подключен",
    "no_access": "Нет прав на данные",
    "provider_no_history": "Поставщик не отдает прошлые данные",
    "site_new": "Сайт новый, данных еще нет",
    "not_applicable": "Показатель для этого сайта не применим",
    "no_rows": "Сервис ответил, что данных за период нет",
    "history_stalled": "Сервис давно не обновлял эти данные",
    "not_collected": "Числа не собрались до первой публикации",  # пишет система, когда ожидание кончилось
}
CONTROL_REASONS = {"no_suitable_page": "Нет подходящей страницы", "single_page_site": "На сайте одна страница"}
DIMENSION_SOURCES = ("search", "goals")  # у них регион, запрос и устройство обязательны (значение all = все)
TARGET_VERSION = re.compile(r"[\w.:@/+-]{1,64}")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
MAX_URL = 500
WAIT = timedelta(hours=26)  # сколько первая статья ждет чисел подключенного источника: суточный сбор и запас
GRACE = timedelta(hours=6)  # столько после первого числа источника ждем остальных: один проход суточного сбора
# события журнала клиента, без адресов и чисел: ждем число источника, число источника появилось, срез запечатан
WAITING, ARRIVED, SEALED = "baseline_waiting", "baseline_arrived", "baseline_sealed"
NO_ACCESS = ("token_rejected", "forbidden", "scope_missing")  # коды сбора, при которых нет прав на данные
FUTURE_SLACK = sh.FUTURE_SLACK


class BaselineError(Exception):
    """Ошибка правила среза: код для ответа, статус HTTP."""

    def __init__(self, code: str, status: int = 400):
        super().__init__(code)
        self.code, self.status = code, status


def _aware(value: datetime) -> datetime:
    return sh._aware(value)


def _text(value, limit: int, code: str, required: bool = True) -> str | None:
    if value is None:
        if required:
            raise BaselineError(code)
        return None
    if not isinstance(value, str) or _CONTROL.search(value):
        raise BaselineError(code)
    value = value.strip()
    if not value:
        if required:
            raise BaselineError(code)
        return None
    if len(value) > limit:
        raise BaselineError(code)
    return value


def _host(url: str) -> str:
    parts = urlsplit(url if "//" in url else "//" + url)
    return (parts.hostname or "").lower().removeprefix("www.")


def _same_host(url: str, site_url: str) -> bool:
    return bool(_host(url)) and _host(url) == _host(site_url)


def _url(value, site_url: str) -> str:
    value = _text(value, MAX_URL, "bad_control_url")
    parts = urlsplit(value)
    if parts.scheme not in ("http", "https") or not parts.hostname or parts.username or parts.password:
        raise BaselineError("bad_control_url")
    if not _same_host(value, site_url):
        raise BaselineError("control_other_site")
    return value


def baseline_of(db: Session, client_id, lock: bool = False) -> SiteBaseline | None:
    """Срез текущего адреса сайта клиента. Срезов может быть несколько (по одному на адрес): после переезда на
    новый адрес начинается новый, прежний остается историей и публикации на новом адресе не открывает."""
    site = db.scalar(select(Site).where(Site.client_id == client_id))
    if site is None:
        return None
    q = select(SiteBaseline).where(SiteBaseline.client_id == client_id, SiteBaseline.site_url == norm_url(site.url))
    q = q.execution_options(populate_existing=True)
    return db.scalar(q.with_for_update() if lock else q)


def _site(db: Session, client_id) -> Site:
    site = db.scalar(select(Site).where(Site.client_id == client_id))
    if site is None:
        raise BaselineError("site_missing", 409)
    return site


def _went_here(sent_to: str | None, site_url: str | None) -> bool:
    """Публикация ушла на этот сайт, а не на прежний домен клиента (Issue #401). Имя с www и без него один сайт.
    Адрес неизвестен (сайта не было): считаем, что сюда, иначе остановили бы сайт, который уже менялся."""
    return sent_to is None or site_url is None or _same_host(sent_to, site_url)


def site_changed(db: Session, client_id) -> bool:
    """Наша сторона уже могла изменить нынешний сайт: на него есть публикация, которая идет, дошла или неизвестна."""
    rows = db.execute(select(Publication.site_url, Site.url).distinct()
                      .outerjoin(Site, Site.client_id == Publication.client_id)
                      .where(Publication.client_id == client_id, _changed_filter())).all()
    return any(_went_here(sent_to, url) for sent_to, url in rows)


def create(db: Session, client_id, user, control_url=None, control_reason=None) -> SiteBaseline:
    """Начать срез (черновик). Один на клиента и адрес сайта; адрес берется из кабинета на этот момент."""
    content.lock_client(db, client_id)
    site = _site(db, client_id)
    if baseline_of(db, client_id) is not None:
        raise BaselineError("exists", 409)
    if site_changed(db, client_id):
        raise BaselineError("already_changed", 409)  # после первого изменения среза «до» уже не бывает
    row = SiteBaseline(client_id=client_id, site_url=norm_url(site.url),
                       created_by=user.id if user is not None else None)
    _set_control(row, control_url, control_reason)
    db.add(row)
    db.flush()
    return row


def norm_url(value: str) -> str:
    return value.strip().rstrip("/").lower()


def _set_control(row: SiteBaseline, control_url, control_reason) -> None:
    if control_url is not None and control_reason is not None:
        raise BaselineError("control_one_of")
    if control_reason is not None and control_reason not in CONTROL_REASONS:
        raise BaselineError("bad_control_reason")
    row.control_url = _url(control_url, row.site_url) if control_url is not None else None
    row.control_reason = control_reason


def set_control(db: Session, client_id, control_url=None, control_reason=None) -> SiteBaseline:
    content.lock_client(db, client_id)
    row = baseline_of(db, client_id, lock=True)
    if row is None:
        raise BaselineError("not_found", 404)
    if row.sealed_at is not None:
        raise BaselineError("sealed", 409)
    _set_control(row, control_url, control_reason)
    db.flush()
    return row


def _dimensions(source: str, status: str, region, query, device) -> tuple:
    if source not in DIMENSION_SOURCES:
        if region is not None or query is not None or device is not None:
            raise BaselineError("bad_dimension")  # измерения есть только у показов и целей
        return None, None, None
    if status != "ok" and region is None and query is None and device is None:
        # у «нет данных» без измерений хранится «все» (all): ключ совпадает с числом на all, и более поздняя запись
        # заменяет прежнюю при смене статуса в любую сторону; число по региону или запросу заменяется «нет данных»
        # с теми же измерениями (приемки PR 397)
        return "all", "all", "all"
    r = _text(region, 64, "region_required")
    q = _text(query, 300, "query_required")
    if device not in DEVICES:
        raise BaselineError("device_required")
    return r, q, device


def add_item(db: Session, client_id, user, *, source: str, origin: str, status: str, subject: str,
             method: str = "manual", captured_at: datetime, data: dict | None = None, reason: str | None = None,
             region=None, query=None, device=None, target_version=None, period_from: datetime | None = None,
             period_to: datetime | None = None) -> SiteBaselineItem:
    """Добавить наблюдение в незапечатанный срез. Проверки чисел те же, что у «Здоровья сайта» (site_health)."""
    content.lock_client(db, client_id)
    row = baseline_of(db, client_id, lock=True)
    if row is None:
        raise BaselineError("not_found", 404)
    if row.sealed_at is not None:
        raise BaselineError("sealed", 409)
    if source not in sh.SOURCES:
        raise BaselineError("unknown_source")
    if origin not in ORIGINS or source not in ORIGINS[origin]["sources"]:
        raise BaselineError("bad_origin")
    if method not in METHODS:
        raise BaselineError("bad_method")
    if status not in ("ok", "unavailable"):
        raise BaselineError("bad_status")
    subj = _text(subject, 300, "bad_subject")
    subj = sh.norm_subject(subj)
    if not subj:
        raise BaselineError("bad_subject")
    moment = now()
    if not isinstance(captured_at, datetime) or captured_at.utcoffset() is None:
        raise BaselineError("bad_captured_at")
    if captured_at > moment + FUTURE_SLACK:
        raise BaselineError("future_date")
    site = _site(db, client_id)
    r, q, d = _dimensions(source, status, region, query, device)
    values = {"baseline_id": row.id, "client_id": client_id, "source": source, "origin": origin, "status": status,
              "subject": subj, "region": r, "query": q, "device": d, "method": method, "captured_at": captured_at,
              "recorded_by": user.id if user is not None else None, "recorded_at": moment,
              "reason": None, "data": None, "target_version": None, "period_from": None, "period_to": None}
    if status == "unavailable":
        if reason not in REASONS:
            raise BaselineError("bad_reason")
        if data is not None or target_version is not None or period_from is not None or period_to is not None:
            raise BaselineError("unavailable_has_numbers")
        values["reason"] = reason
    else:
        if reason is not None:
            raise BaselineError("ok_has_reason")
        try:
            clean = sh._clean(source, data)
            if all(v is None for v in clean.values()):
                raise sh.MetricError("no_numbers")
            sh._check_consistency(source, clean)
            sh._check_time(period_from, moment, sh.PERIOD_SLACK)
            sh._check_time(period_to, moment, sh.PERIOD_SLACK)
        except sh.MetricError as exc:
            raise BaselineError("bad_numbers:" + str(exc)) from None
        if sh.SOURCES[source].get("period"):
            if period_from is None or period_to is None:
                raise BaselineError("period_required")
            if period_from > period_to:
                raise BaselineError("bad_period")
            if period_to > captured_at + sh.PERIOD_SLACK:
                raise BaselineError("period_after_capture")
        elif period_from is not None or period_to is not None:
            raise BaselineError("period_not_allowed")
        if source == "goals":
            tv = _text(target_version, 64, "target_version_required")
            if not TARGET_VERSION.fullmatch(tv):
                raise BaselineError("bad_target_version")
            values["target_version"] = tv
        elif target_version is not None:
            raise BaselineError("target_version_goals_only")
        if origin in ("yandex_webmaster", "yandex_metrika", "pagespeed"):
            expected = sh.subject_of(source, site)
            if expected is None or subj != sh.norm_subject(expected):
                raise BaselineError("subject_mismatch", 409)  # объект не тот, что выбран в кабинете
        values.update(data=clean, period_from=period_from, period_to=period_to)
    item = SiteBaselineItem(**values)
    db.add(item)
    db.flush()
    return item


def default_target_version(site: Site, data) -> str | None:
    """Версия целей по умолчанию для копии чисел Метрики (Issue #625): счетчик и отпечаток набора целей-заявок
    (leads_set), если число заявок посчитано по нынешнему выбору, иначе metrika-<счетчик>-visits. «До» и «после»
    сравнимы только при той же версии. Предел: отпечаток это набор номеров целей, правку условий цели в самой Метрике
    он не видит; для этого человек задает свою версию. Без счетчика None (до этого capture не доходит: без счетчика
    объект целей не выбран, копия дает subject_changed или no_data)."""
    if not site.metrika_counter_id:
        return None
    fp = data.get("leads_set") if isinstance(data, dict) else None
    if isinstance(fp, int) and not isinstance(fp, bool):
        return "metrika-%d-leads-%d" % (site.metrika_counter_id, fp)
    return "metrika-%d-visits" % site.metrika_counter_id


def _metric(db: Session, client_id, source: str) -> SiteMetric | None:
    return db.scalar(select(SiteMetric).where(SiteMetric.client_id == client_id, SiteMetric.source == source)
                     .execution_options(populate_existing=True))


def _not_fresh(site: Site, source: str, row: SiteMetric | None) -> str | None:
    """Почему число проекции нельзя скопировать в срез. None: можно."""
    spec, expected = sh.SOURCES[source], sh.subject_of(source, site)
    if row is None or row.status != "ok" or row.data is None:
        return "no_data"
    if expected is None or row.subject != sh.norm_subject(expected):
        return "subject_changed"
    if now() - _aware(row.fetched_at) > timedelta(days=spec["fresh_days"]) or sh.history_stalled(spec, row):
        return "stale"  # застывшая история Вебмастера (Issue #607) тоже не свежая
    return None


def capture_projection(db: Session, client_id, user, target_version: str | None = None) -> dict[str, str]:
    """Скопировать в срез текущие числа «Здоровья сайта» (то, что собрали сборщики). Источник без свежих чисел по
    выбранному объекту пропускается с причиной: «нет данных» отдельно записывает человек или auto_seal.
    Версия целей без явной: default_target_version (счетчик и набор целей-заявок, Issue #625).
    Возвращает {источник: added или код причины}."""
    content.lock_client(db, client_id)
    site = _site(db, client_id)
    out: dict[str, str] = {}
    for source in REQUIRED_SOURCES:
        row, spec = _metric(db, client_id, source), sh.SOURCES[source]
        code = _not_fresh(site, source, row)
        if code is not None:
            out[source] = code
            continue
        data = sh.goals_for_capture(site, row.data) if source == "goals" else row.data
        version = (target_version or default_target_version(site, data)) if source == "goals" else None
        if source == "goals" and not version:
            out[source] = "target_version_required"
            continue
        dims = {"region": "all", "query": "all", "device": "all"} if source in DIMENSION_SOURCES else {}
        try:
            add_item(db, client_id, user, source=source, origin=PROJECTION_ORIGIN[source], status="ok",
                     subject=row.subject, method="projection", captured_at=_aware(row.fetched_at), data=data,
                     # у источников без периода period_to это дата последнего реального наблюдения (Issue #607), в
                     # срез она не идет: срез снимает числа, а не историю
                     period_from=spec.get("period") and row.period_from and _aware(row.period_from) or None,
                     period_to=spec.get("period") and row.period_to and _aware(row.period_to) or None,
                     target_version=version, **dims)
        except BaselineError as exc:
            out[source] = exc.code
            continue
        out[source] = "added"
    return out


def effective_items(db: Session, baseline_id) -> list[SiteBaselineItem]:
    """Действующие наблюдения: по каждому ключу (источник, поставщик, регион, запрос, устройство, у Google еще
    объект) самое позднее.
    Прежние остаются в базе, но «действующими» не считаются."""
    rows = db.scalars(select(SiteBaselineItem).where(SiteBaselineItem.baseline_id == baseline_id)
                      .order_by(SiteBaselineItem.recorded_at, SiteBaselineItem.id)).all()
    last: dict[tuple, SiteBaselineItem] = {}
    for it in rows:
        # прежние строки Google (запись закрыта в Issue #502): домен и префикс URL в Search Console, разные свойства
        # GA4 разные объекты: объект в ключе;
        # у Яндекса и PageSpeed объект один (сверяется с кабинетом) и в ключ не входит
        last[(it.source, it.origin, it.region, it.query, it.device,
              it.subject if it.origin.startswith("google") else None)] = it
    return sorted(last.values(), key=lambda i: (REQUIRED_SOURCES.index(i.source), i.origin, i.recorded_at))


def missing_sources(items: list[SiteBaselineItem]) -> list[str]:
    have = {i.source for i in items}
    return [s for s in REQUIRED_SOURCES if s not in have]


def seal(db: Session, client_id, user) -> SiteBaseline:
    """Запечатать срез. Условия: по каждому источнику есть действующее наблюдение, есть контрольная страница или
    причина ее отсутствия, адрес сайта прежний, сайт еще не менялся нашей стороной."""
    content.lock_client(db, client_id)
    row = baseline_of(db, client_id, lock=True)
    if row is None:
        raise BaselineError("not_found", 404)
    if row.sealed_at is not None:
        raise BaselineError("sealed", 409)
    if site_changed(db, client_id):
        raise BaselineError("already_changed", 409)
    if missing_sources(effective_items(db, row.id)):
        raise BaselineError("incomplete", 409)
    if row.control_url is None and row.control_reason is None:
        raise BaselineError("control_missing", 409)
    row.sealed_at = now()
    row.sealed_by, row.sealed_role = (user.id, user.platform_role) if user is not None else (None, "system")
    db.flush()
    return row


def publish_gate(db: Session, client_id) -> str | None:
    """None: публикацию на сайт можно начинать. Иначе код причины остановки. Вызывает публикатор под блокировкой
    клиента перед захватом публикации канала site. Если сайт уже менялся нашей стороной, срез «до» поздно
    требовать: остановка оставила бы повтор неопределенной публикации навсегда без пользы. После переезда повтор
    уходит уже на новый сайт и ждет его среза, но не навсегда: пока стоп стоит, срез можно снять (create и seal
    отказывают по тому же признаку site_changed)."""
    if site_changed(db, client_id):
        return None
    row = baseline_of(db, client_id)
    if row is None:
        return "baseline_missing"
    if row.sealed_at is None:
        return "baseline_unsealed"
    return None


def _mark(site: Site, source: str) -> str:
    """Источник вместе с его объектом и адресом сайта. В журнал клиента сами адреса не пишем."""
    parts = (norm_url(site.url), source, sh.subject_of(source, site) or "")
    return hashlib.sha256("\0".join(parts).encode()).hexdigest()


def _first_event(client_id, site: Site, source: str, action: str):
    return select(func.min(AuditLog.created_at)).where(
        AuditLog.client_id == client_id, AuditLog.action == action,
        AuditLog.detail["mark"].as_string() == _mark(site, source))


def _waits_since(db: Session, client_id, site: Site, source: str, row: SiteMetric | None) -> datetime | None:
    """Когда статья начала ждать число источника. None: еще не начинала. Ожидание, начатое до числа, которое пришло и
    успело устареть, закончилось этим числом: ждем заново. Число младше fresh_days срок не сдвигает, иначе источник,
    который отвечает через раз, держал бы статью без конца."""
    query = _first_event(client_id, site, source, WAITING)
    if (row is not None and row.data is not None and row.subject == sh.norm_subject(sh.subject_of(source, site))
            and _outdated(source, row.fetched_at)):
        query = query.where(AuditLog.created_at > row.fetched_at)
    at = db.scalar(query)
    return None if at is None else _aware(at)


def _outdated(source: str, at: datetime) -> bool:
    return now() - _aware(at) > timedelta(days=sh.SOURCES[source]["fresh_days"])


def _absence(site: Site, source: str, row: SiteMetric | None) -> tuple[str, bool]:
    """(причина «нет данных», ждать ли число) для источника без свежего числа."""
    subject = sh.subject_of(source, site)
    if subject is None:
        return "not_connected", False
    if row is not None and row.subject == sh.norm_subject(subject):
        if row.status == "ok" and sh.history_stalled(sh.SOURCES[source], row):
            return "history_stalled", False  # сбор свежий, а наблюдение давнее: новый сбор вернет то же самое
        if row.status == "error" and row.error == "no_rows" and not _outdated(source, row.attempted_at):
            return "no_rows", False  # проверка была, данных за период нет: ждать нечего
        if row.status == "error" and row.error == "wm_not_loaded" and not row.data:
            return "site_new", True  # сайт недавно в Вебмастере: число еще может прийти до конца ожидания
        if row.status == "error" and row.error in NO_ACCESS:
            return "no_access", True
    return "not_collected", True


class _Plan(NamedTuple):
    state: str  # open, seal, wait или manual: смысл в auto_plan
    absent: dict[str, str] = {}  # источник без числа: причина «нет данных»
    notes: tuple[tuple[str, str], ...] = ()  # (событие, источник), которых еще нет в журнале ожидания
    start: bool = False  # срок ожидания начнет только запись в журнал


def _plan(db: Session, client_id, moment: datetime) -> _Plan:
    if publish_gate(db, client_id) is None:
        return _Plan("open")
    site = db.scalar(select(Site).where(Site.client_id == client_id))
    if site is None or baseline_of(db, client_id) is not None:
        return _Plan("manual")
    absent, pending, ready = {}, {}, {}
    for source in REQUIRED_SOURCES:
        row = _metric(db, client_id, source)
        if _not_fresh(site, source, row) is None:
            ready[source] = row
            continue
        absent[source], waits = _absence(site, source, row)
        if waits:
            pending[source] = row
    if pending:
        since = {source: _waits_since(db, client_id, site, source, row) for source, row in pending.items()}
        came = {source: db.scalar(_first_event(client_id, site, source, ARRIVED)) for source in ready}
        new = tuple((WAITING, s) for s, at in since.items() if at is None)
        seen = tuple((ARRIVED, s) for s, at in came.items() if at is None)
        if new or any(moment - at < WAIT for at in since.values()):
            return _Plan("wait", absent, new + seen, bool(new))
        # первое число источника дает остальным GRACE один раз: дальше сборы того же источника срок не сдвигают
        if any(moment - _aware(at) < GRACE if at is not None else now() - _aware(ready[s].fetched_at) < GRACE
               for s, at in came.items()):
            return _Plan("wait", absent, seen, bool(seen))
    return _Plan("seal" if ready else "manual", absent)


def auto_plan(db: Session, client_id, moment: datetime) -> tuple[str, dict[str, str]]:
    """Что auto_seal сделает сейчас, только чтение: (состояние, {источник без числа: причина «нет данных»}).
    open: стопа нет. seal: снимет и запечатает. wait: ждет чисел подключенного источника.
    manual: решает человек (срез уже начат человеком, нет сайта или чисел нет ни по одному показателю, решение 157).
    Каждый источник ждем WAIT от начала его ожидания и GRACE от первого числа каждого другого источника: сборщики
    пишут источники по очереди, и после сбоя недостающее число может прийти следом."""
    return _plan(db, client_id, moment)[:2]


def manual_state(db: Session, client_id, moment: datetime) -> str:
    """Для кнопки ручной публикации, только чтение: состояние auto_plan или start, если ожидание начнет нажатие."""
    plan = _plan(db, client_id, moment)
    return "start" if plan.start else plan.state


def note_wait(db: Session, client_id, moment: datetime) -> None:
    """Записать в журнал, каких источников ждем и какие уже есть. Повторно то же не пишется."""
    content.lock_client(db, client_id)
    site = db.scalar(select(Site).where(Site.client_id == client_id))
    for action, source in _plan(db, client_id, moment).notes:
        content.audit(db, client_id, action, role="system", object_id=client_id, now=moment, source=source,
                      mark=_mark(site, source))
    db.flush()


def auto_seal(db: Session, client_id, moment: datetime) -> str | None:
    """Снять и запечатать срез перед первой публикацией на сайт (решение 1313). None: публиковать можно, иначе wait или
    manual (auto_plan). Начатый человеком и запечатанный срез не меняется. Система черновиков не оставляет: срез
    создается и печатается в одной транзакции. Контрольная страница: главная, статьями мы ее не меняем."""
    content.lock_client(db, client_id)
    state, absent = auto_plan(db, client_id, moment)
    if state == "open":
        return None
    site = db.scalar(select(Site).where(Site.client_id == client_id))
    if state == "seal":
        try:
            with db.begin_nested():
                create(db, client_id, None, control_url=site.url)
                got = capture_projection(db, client_id, None)
                for source in REQUIRED_SOURCES:
                    if got[source] == "added":
                        continue
                    add_item(db, client_id, None, source=source, origin=PROJECTION_ORIGIN[source], status="unavailable",
                             subject=sh.subject_of(source, site) or norm_url(site.url), method="projection",
                             captured_at=now(), reason=absent.get(source, "not_collected"))
                if "added" not in got.values():
                    raise BaselineError("incomplete", 409)  # числа не прошли проверку каталога: решает человек
                seal(db, client_id, None)
                content.audit(db, client_id, SEALED, role="system", object_id=client_id, now=moment,
                              no_data=sorted(s for s in got if got[s] != "added"))
            return None
        except BaselineError:
            return "manual"
    if state == "wait":
        note_wait(db, client_id, moment)
    return state


def _changed_filter():
    return (Publication.channel == "site") & (
        Publication.status.in_(("published", "publishing", "unknown", "awaiting")) | Publication.maybe_posted.is_(True))


def _waiting_query():
    """Строки сайта, которые можно было бы выпускать сейчас, если бы не срез (публикатором или вручную: ручную
    публикацию держит тот же стоп, content.site_ready): статья согласована в нынешней версии, не
    снята, дата выхода наступила, строка не отложена (not_before) и не ждет сверки после восстановления, клиент не на
    паузе (условия выборки publisher._claim; приемка PR 702, С3). Остановку service_hold и запрет после
    восстановления базы не учитывает: это редкие состояния со своими экранами."""
    t = now()
    return (select(Publication.client_id, func.count()).join(Article, Article.id == Publication.article_id)
            .join(Client, Client.id == Publication.client_id)
            .where(Publication.channel == "site", Publication.status == "pending", Article.status == "approved",
                   Article.approved_sha256 == Article.content_sha256, Article.withdrawn_at.is_(None),
                   Publication.restore_check.is_(False),
                   (Publication.not_before.is_(None)) | (Publication.not_before <= t),
                   (Article.publish_after.is_(None)) | (Article.publish_after <= t),
                   Client.publishing_paused_at.is_(None))
            .group_by(Publication.client_id))


def list_states(db: Session, client_ids: list) -> dict:
    """Состояние среза для списка клиентов в админке (Issue #625), четырьмя запросами на страницу:
    {client_id: {"state", "waiting"}}. state: no_site (адреса нет), sealed (срез текущего адреса запечатан, в том
    числе после первой статьи), late (не запечатан, а сайт уже менялся нашей стороной: срез «до» снять поздно, стоп
    не ставится, решение 85), draft, none. Печать проверяется раньше изменения сайта (приемка PR 702, С1).
    waiting: строки сайта, которые можно выпускать сейчас, но держит срез (_waiting_query; 0, если срез не
    мешает). У клиента без сайта стоп тоже стоит (publish_gate: baseline_missing), его строки считаются."""
    if not client_ids:
        return {}
    sites = dict(db.execute(select(Site.client_id, Site.url).where(Site.client_id.in_(client_ids))).all())
    rows = db.execute(select(SiteBaseline.client_id, SiteBaseline.site_url, SiteBaseline.sealed_at)
                      .where(SiteBaseline.client_id.in_(client_ids))).all()
    current = {cid: sealed for cid, url, sealed in rows if cid in sites and url == norm_url(sites[cid])}
    sent = db.execute(select(Publication.client_id, Publication.site_url).distinct()
                      .where(Publication.client_id.in_(client_ids), _changed_filter())).all()
    changed = {cid for cid, sent_to in sent if _went_here(sent_to, sites.get(cid))}
    waiting = dict(db.execute(_waiting_query().where(Publication.client_id.in_(client_ids))).all())
    out = {}
    for cid in client_ids:
        if cid not in sites:
            state = "no_site"
        elif current.get(cid) is not None:
            state = "sealed"
        elif cid in changed:
            state = "late"
        else:
            state = "draft" if cid in current else "none"
        # стоит ли публикация, решает то же правило, что publish_gate: сайт не менялся и печати нет
        blocked = cid not in changed and state != "sealed"
        out[cid] = {"state": state, "waiting": waiting.get(cid, 0) if blocked else 0}
    return out


def hints(site: Site | None) -> dict:
    """Подсказки экрана среза по каждому источнику (Issue #625): объект, выбранный в кабинете (None: не выбран), с
    каким объектом записывать «нет данных» и предложенная причина. Причину выбирает человек: экран только
    подставляет not_connected, если объект источника в кабинете не выбран (здесь «нет данных» пишет человек,
    решение 85; срез системы: auto_seal)."""
    if site is None:
        return {}
    out = {}
    for source in REQUIRED_SOURCES:
        subject = sh.subject_of(source, site)
        out[source] = {"title": sh.SOURCES[source]["title"], "origin": PROJECTION_ORIGIN[source],
                       "origin_title": ORIGINS[PROJECTION_ORIGIN[source]]["title"],
                       "subject": subject, "record_subject": subject or norm_url(site.url),
                       "suggest": None if subject else "not_connected",
                       "metrics": {m[0]: m[1] for m in sh.SOURCES[source]["metrics"]}}
    return out


def _iso(value):
    return None if value is None else _aware(value).isoformat()


def view(db: Session, client_id) -> dict:
    """Состояние среза для админки: что снято, чего не хватает, можно ли начинать публикации."""
    row = baseline_of(db, client_id)
    changed = site_changed(db, client_id)
    site = db.scalar(select(Site).where(Site.client_id == client_id))
    gate = publish_gate(db, client_id)
    waiting = db.execute(_waiting_query().where(Publication.client_id == client_id)).first()
    common = {"site_url_now": norm_url(site.url) if site else None, "hints": hints(site),
              "waiting": (waiting[1] if waiting else 0) if gate else 0,
              "reasons": REASONS, "control_reasons": CONTROL_REASONS}
    firsts = db.execute(select(Publication.site_url, func.min(Publication.published_at)).where(
        Publication.client_id == client_id, Publication.channel == "site", Publication.status == "published")
        .group_by(Publication.site_url)).all()
    home = site.url if site else None  # дальше выход первой статьи на нынешнем сайте, а не на прежнем домене
    first_change = min((at for sent_to, at in firsts if at is not None and _went_here(sent_to, home)), default=None)
    total = db.scalar(select(func.count()).select_from(SiteBaseline).where(SiteBaseline.client_id == client_id))
    others = total - (1 if row else 0)  # срезы прежних адресов сайта: история, текущий адрес не открывают
    if row is None:
        return {"state": "none", "other_site_baselines": others, "changed": changed,
                "first_change_at": _iso(first_change),
                "gate": gate, "required_sources": list(REQUIRED_SOURCES), "items": [],
                "missing": list(REQUIRED_SOURCES), **common}
    items = effective_items(db, row.id)
    miss = missing_sources(items)
    state = "sealed" if row.sealed_at is not None else "draft"
    late = row.sealed_at is not None and first_change is not None and _aware(row.sealed_at) > _aware(first_change)
    return {
        "state": state, "other_site_baselines": others, "site_url": row.site_url, "changed": changed,
        "first_change_at": _iso(first_change),
        "created_at": _iso(row.created_at), "sealed_at": _iso(row.sealed_at), "late": late,
        "control": {"url": row.control_url, "reason": row.control_reason},
        "gate": gate, "required_sources": list(REQUIRED_SOURCES), "missing": miss, **common,
        "all_unavailable": bool(items) and all(i.status == "unavailable" for i in items),
        "items": [{
            "id": str(i.id), "source": i.source, "origin": i.origin, "status": i.status, "reason": i.reason,
            "subject": i.subject, "region": i.region, "query": i.query, "device": i.device, "method": i.method,
            "target_version": i.target_version, "data": i.data, "period_from": _iso(i.period_from),
            "period_to": _iso(i.period_to), "captured_at": _iso(i.captured_at), "recorded_at": _iso(i.recorded_at),
        } for i in items],
    }


def parse_id(raw: str) -> uuid.UUID:
    try:
        return uuid.UUID(raw)
    except (ValueError, AttributeError, TypeError):
        raise BaselineError("not_found", 404) from None
