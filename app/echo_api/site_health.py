"""Здоровье сайта клиента (Issue #114): один ответ из независимых источников.

Правила (docs/CABINET.md, AGENTS.md «Честность»):
- у каждого источника свой статус, дата и происхождение; сбой или отсутствие одного не прячет и не меняет другие
  (каждый источник собирается под своим try, ошибка превращается в статус error без текста и значений);
- нет данных = null и статус no_data, ноль и пустая строка вместо этого не ставятся;
- позиции только из Вебмастера клиента (источник search), выдачу сами не снимаем;
- обещаний позиций и трафика здесь нет: только то, что измерено, с датой.

Числа от сборщиков (Вебмастер, Метрика, PageSpeed) приходят через record(): значения проверяются по каталогу SOURCES,
токены и ответы Яндекса в базу не пишутся. Успех и сбой одного источника сравниваются по времени попытки
(attempted_at), а не по дате данных; у источников с периодом (search, goals) период обязателен с обоими краями.
Сами сборщики (Issue #35, #36, #38) в этом модуле не живут и платных
запросов не делают.
"""
import contextlib
import logging
import math
import sys
from datetime import UTC, date, datetime, timedelta, timezone

from sqlalchemy import case, delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from echo_api import connections as conns
from echo_api import google_oauth as go
from echo_api import lead_goals, site_check
from echo_api import webmaster as wm
from echo_api import webmaster_sitemap as sm
from echo_api.models import Site, SiteMetric, SiteMetricHistory, WmSnapshot, WmSync, now

log = logging.getLogger("echo_api.site_health")

# метрика: (ключ, подпись, единица, целое ли, наименьшее, наибольшее)
SOURCES = {
    "indexing": {
        "title": "Индексация статей",
        "origin": "Яндекс Вебмастер",
        "fresh_days": 3,  # сбор раз в сутки (docs/SEO-INTEGRATIONS.md, раздел 7), запас на выходные
        "needs": "webmaster",
        "metrics": [
            ("articles_published", "Статей опубликовано", "шт.", True, 0, 100_000),
            ("articles_in_search", "Из них в поиске", "шт.", True, 0, 100_000),
            ("articles_not_in_search_14d", "Не в поиске дольше 14 дней", "шт.", True, 0, 100_000),
            ("pages_in_search", "Страниц сайта в поиске", "шт.", True, 0, 100_000_000),
        ],
    },
    "search": {
        "title": "Показы и клики в Яндексе",
        "origin": "Яндекс Вебмастер",
        "fresh_days": 3,
        "needs": "webmaster",
        "period": True,  # числа за отрезок дат: оба края обязательны
        "metrics": [
            ("impressions", "Показы", "шт.", True, 0, 10**12),
            ("clicks", "Клики", "шт.", True, 0, 10**12),
            ("avg_position", "Средняя позиция по данным Вебмастера", "", False, 1, 10_000),
        ],
    },
    "diagnostics": {
        "title": "Диагностика сайта в Вебмастере",
        "origin": "Яндекс Вебмастер",
        "fresh_days": 3,  # сбор раз в сутки (docs/SEO-INTEGRATIONS.md, раздел 7)
        "needs": "webmaster",
        "metrics": [
            ("problems_fatal", "Фатальные проблемы", "шт.", True, 0, 100_000),
            ("problems_critical", "Критические проблемы", "шт.", True, 0, 100_000),
            ("problems_possible", "Возможные проблемы", "шт.", True, 0, 100_000),
            ("problems_recommendation", "Рекомендации", "шт.", True, 0, 100_000),
        ],
    },
    "goals": {
        "title": "Цели и визиты",
        "origin": "Яндекс Метрика",
        "fresh_days": 3,
        "needs": "metrika",
        "period": True,
        "metrics": [
            # визиты без роботов и с ними: фильтр роботов Метрики (Issue #606, B5.26) по справочнику, живая проверка на
            # счетчике Лиды решает, нужна ли вторая строка; None = Метрика не приняла фильтр или не дала число
            ("visits_no_robots", "Визиты на сайт без роботов (все источники трафика)", "шт.", True, 0, 10**12),
            ("visits", "Все визиты на сайт без фильтра роботов (все источники трафика)", "шт.", True, 0, 10**12),
            # заявки: достижения целей-заявок, их выбрал человек или сервер (Issue #603, B14.7, решение 138 предв.)
            ("leads", "Заявки (достижения целей, отмеченных заявками)", "шт.", True, 0, 10**12),
            # служебный отпечаток набора целей, по которому посчитаны заявки (lead_goals.fingerprint): в ответ не идет
            ("leads_set", "Набор целей-заявок (служебный)", "", True, 0, 2**32),
        ],
    },
    # Google (Issue #335): Search Console и GA4 выбранного клиентом сайта и ресурса. Отдельные источники и отдельные
    # блоки: Яндекс и Google не складываются в одно число (AGENTS.md, «Отчеты клиентам»). Пишет сборщик google_metrics.
    "google_search": {
        "title": "Показы и клики в Google",
        "origin": "Google Search Console",
        "fresh_days": 3,  # сбор раз в сутки, запас на выходные
        "needs": "google_gsc",
        "period": True,
        "metrics": [
            ("impressions", "Показы", "шт.", True, 0, 10**12),
            ("clicks", "Клики", "шт.", True, 0, 10**12),
            ("ctr", "CTR (доля кликов от показов)", "%", False, 0, 100),
            ("avg_position", "Средняя позиция по данным Search Console", "", False, 1, 10_000),
        ],
    },
    # Генеративный поиск Google (Issue #605, #318): Search Console, searchAnalytics.query с scope=generativeAi (AI
    # Overviews, AI Mode). Отдельный источник и отдельные числа: с «Показы и клики в Google» не складываются. Средней
    # позиции и разреза по запросам в этом режиме у Google нет, поэтому позиции в списке чисел нет.
    "google_genai": {
        "title": "Показы и клики в генеративном поиске Google",
        "origin": "Google Search Console, генеративный поиск",
        "fresh_days": 3,
        "needs": "google_gsc",
        "period": True,
        "metrics": [
            ("impressions", "Показы в генеративном поиске", "шт.", True, 0, 10**12),
            ("clicks", "Клики из генеративного поиска", "шт.", True, 0, 10**12),
            ("ctr", "CTR (доля кликов от показов)", "%", False, 0, 100),
        ],
    },
    "google_traffic": {
        "title": "Визиты по данным Google Analytics 4",
        "origin": "Google Analytics 4",
        "fresh_days": 3,
        "needs": "google_ga4",
        "period": True,
        "metrics": [
            ("sessions", "Сеансы (визиты) на сайт, все источники", "шт.", True, 0, 10**12),
            ("users", "Пользователи", "шт.", True, 0, 10**12),
        ],
    },
    "speed": {
        "title": "Скорость главной страницы",
        "origin": "Google PageSpeed Insights",
        "fresh_days": 14,  # сбор раз в неделю
        "needs": None,
        "metrics": [
            ("perf_mobile", "Оценка скорости на телефоне", "из 100", True, 0, 100),
            ("perf_desktop", "Оценка скорости на компьютере", "из 100", True, 0, 100),
            ("lcp_ms", "Загрузка главного блока (LCP)", "мс", True, 0, 600_000),
            ("cls", "Сдвиг макета (CLS)", "", False, 0, 100),
        ],
    },
}
# показатели, которые в ответ кабинета не идут (служебные), и прежние ключи, которые читаются, но не показываются
INTERNAL_METRICS = {"goals": frozenset({"leads_set"})}
LEGACY_METRICS = {"goals": frozenset({"goal_reaches"})}  # сумма достижений ВСЕХ целей до решения 138: это не заявки
LEADS_NOT_CHOSEN = "Цели заявок не выбраны"
LEADS_NO_DATA = ("Нет данных по выбранным целям. Если вы недавно меняли цели, число появится после ближайшего сбора; "
                 "если цель удалили в Метрике, выберите цели заново в «Настройках»")
# Цели взял сервер (решение 2042): выбранные заново стали бы ручными, и новых сервер уже не брал бы
LEADS_NO_DATA_AUTO = (
    "Нет данных по выбранным целям: число появится после удачного сбора, а если цели новые, с первой заявкой или "
    "через месяц. Если цели удалили в Метрике, подходящие, если они есть в счетчике, возьмем сами, выбирать заново не "
    "нужно")
# Закрытый список кодов сбоя сбора: сборщик передает только эти константы, любая другая строка (текст исключения,
# кусок токена, кода подтверждения, секрета приложения) превращается в «error».
# Вебмастер ответил, что данных по сайту нет, и это не сбой (№1206, замечание 50): сайт недавно добавлен, Яндекс его еще
# не прочитал; сайта нет в поиске (у нового это обычно, у старого повод проверить, не закрыт ли он от поиска)
WM_NOT_READY = frozenset({"wm_not_loaded", "wm_not_indexed"})
ERROR_CODES = frozenset({"error", "yandex_unavailable", "token_rejected", "rate_limited", "bad_response", "timeout",
                         "quota_exceeded", "not_found", "forbidden",
                         # Google (google_metrics): код ApiError.code, без текста ответа
                         "unavailable", "scope_missing", "app_unavailable",
                         # Google ответил, но строк нет (новый сайт, ресурс без сеансов), или Метрика за окно не
                         # насчитала ни одного визита (решение 876): проверка была, числа нет
                         "no_rows", *WM_NOT_READY})
GOOGLE_KEYS = ("google_search", "google_genai", "google_traffic")
GENAI_NOTE = ("Отдельный замер генеративного поиска Google: с показами и кликами поиска выше он не складывается. "
              "Средней позиции и разреза по запросам Google в этом режиме не дает.")
GOOGLE_NEEDS = {"google_gsc": go.GSC_SCOPE, "google_ga4": go.GA4_SCOPE}  # какое право нужно источнику
PROBE_FRESH_DAYS = 14
PERIOD_SLACK = timedelta(days=1)  # конец периода не позже времени получения чисел плюс запас на часовые пояса
PERIOD_LAG_DAYS = 4  # данные Вебмастера и Метрики приходят с задержкой (SEO-INTEGRATIONS, раздел 7)
CONNECTION_FRESH_DAYS = 3  # ежедневная проверка живости токена (token_health)
SITEMAP_FRESH_DAYS = 3  # карту читает ежедневный сбор Вебмастера (webmaster_collect)
LATE_DAYS = 14  # страница, опубликованная давнее, но не найденная в поиске, это сигнал (docs/SEO-INTEGRATIONS.md, §7)
FIXED_TITLES = {
    "probe": "Проверка сайта",
    "connection": "Подключение Яндекса",
    "webmaster": "Права на сайт в Вебмастере",
    "sitemap": "Карта сайта в Вебмастере",
}
ENGINE_TEXT = {"wordpress": "WordPress", "tilda": "Tilda", "bitrix": "Битрикс", "static": "Сайт из файлов",
               "unknown": "Не определился"}


class MetricError(ValueError):
    """Сборщик передал неверные числа: запись не делается."""


def _number(value, integer: bool, low, high):
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise MetricError("not_a_number")
    if isinstance(value, float) and not math.isfinite(value):
        raise MetricError("not_finite")
    if integer:
        if isinstance(value, float):
            if value != int(value):
                raise MetricError("not_integer")
            value = int(value)
    if not low <= value <= high:
        raise MetricError("out_of_range")
    return value


def _clean(source: str, data: dict) -> dict:
    """Оставить только известные ключи с допустимыми числами; None = «нет данных» по этому числу."""
    spec = SOURCES[source]
    known = {m[0]: m for m in spec["metrics"]}
    if not isinstance(data, dict) or set(data) - set(known):
        raise MetricError("unknown_key")
    out = {}
    for key, value in data.items():
        _, _, _, integer, low, high = known[key]
        out[key] = None if value is None else _number(value, integer, low, high)
    return out


FUTURE_SLACK = timedelta(minutes=5)


def norm_subject(value: str) -> str:
    """Один вид записи объекта и при записи, и при чтении: без пробелов и косой черты на конце, в нижнем регистре."""
    return value.strip().rstrip("/").lower()


def subject_of(source: str, site: Site) -> str | None:
    """К чему относятся числа: сайт Вебмастера, счетчик Метрики или адрес сайта. Сменился объект: числа прежнего
    не показываются для нового (docs/CABINET.md). None = объект не выбран."""
    needs = SOURCES[source]["needs"]
    if needs == "webmaster":
        return norm_subject(site.webmaster_host_id) if site.webmaster_host_id else None
    if needs == "metrika":
        return str(site.metrika_counter_id) if site.metrika_counter_id else None
    if needs == "google_gsc":
        return norm_subject(site.gsc_site_url) if site.gsc_site_url else None
    if needs == "google_ga4":
        return str(site.ga4_property_id) if site.ga4_property_id else None
    return norm_subject(site.url)


def _check_time(value: datetime | None, moment: datetime, slack: timedelta) -> None:
    if value is None:
        return
    if not isinstance(value, datetime):
        raise MetricError("not_datetime")  # date, строка и число не время: у них нет пояса, а у date и сравнения
    if value.utcoffset() is None:  # tzinfo есть, а смещения нет: сравнение с aware-временем падало бы TypeError
        raise MetricError("naive_time")  # время без пояса база положила бы по настройке сессии
    if value > moment + slack:
        raise MetricError("future_date")


def _check_consistency(source: str, c: dict) -> None:
    def num(key):
        return c.get(key)

    if source == "indexing":
        pub, found, late, pages = (num("articles_published"), num("articles_in_search"),
                                   num("articles_not_in_search_14d"), num("pages_in_search"))
        if pub is not None and found is not None and found > pub:
            raise MetricError("inconsistent")
        if pub is not None and late is not None and late > pub:
            raise MetricError("inconsistent")
        if pub is not None and found is not None and late is not None and found + late > pub:
            raise MetricError("inconsistent")
        if pages is not None and found is not None and pages < found:
            raise MetricError("inconsistent")
    if source == "goals":
        humans, visits = num("visits_no_robots"), num("visits")
        if humans is not None and visits is not None and humans > visits:
            raise MetricError("inconsistent")  # без роботов визитов не больше, чем всех
    if source in ("search", "google_search", "google_genai"):
        shows, clicks, pos = num("impressions"), num("clicks"), num("avg_position")
        if shows is not None and clicks is not None and clicks > shows:
            raise MetricError("inconsistent")
        if shows == 0 and pos is not None:
            raise MetricError("inconsistent")  # позиции без показов не бывает


def _not_newer(moment: datetime):
    """Условие записи: в базе нет прогона новее. Время строки это позднее из «начала прогона» и «получения чисел»:
    прежний код (откат релиза) обновляет строку, не трогая attempted_at, и тогда fetched_at тоже считается."""
    return func.greatest(SiteMetric.attempted_at, SiteMetric.fetched_at) <= moment


# История по дням (Issue #602, решение 136 предв.): строка site_metric_history на клиента, источник, объект и день.
MSK = timezone(timedelta(hours=3))  # день ряда по Москве, как окно Метрики (metrika_collect.MSK)
# срок хранения истории: «с начала сотрудничества» (решение владельца 16.12) и догрузка прошлых данных (Search Console
# до 16 месяцев) плюс срок услуги; около 7 строк в сутки на клиента
HISTORY_DAYS = 1100


def history_day(period_to: datetime | None, fetched_at: datetime) -> date:
    """День точки ряда: последний день окна чисел (у источников с периодом), иначе день получения чисел; по Москве.
    Края окон сборщиков (полночь UTC у Вебмастера и Google, 23:59:59 по Москве у Метрики) дают свою календарную дату."""
    return (period_to or fetched_at).astimezone(MSK).date()


def history_grain(source: str) -> str:
    """Что за точку дает сбор источника: сумму за окно сборщика (источники с периодом) или состояние на день."""
    return "window" if SOURCES[source].get("period") else "snapshot"


def _remember(db: Session, values: dict) -> None:
    """Добавить точку истории (вызывается из record после того, как запись site_metric легла, в той же транзакции).
    Два сбора за один день: остается более поздний по fetched_at. Тут же очистка строк этого клиента и источника
    старше HISTORY_DAYS (по индексу уникальности, не больше сотен строк). Сбой здесь не отменяет запись нынешних
    чисел: вызывающий откатывает только точку сохранения истории."""
    # у источника без периода (indexing) period_to это дата последнего реального наблюдения (Issue #607), а не день
    # точки: точка снимка датируется днем получения, иначе застывшая история затирала бы одну давнюю точку
    day = history_day(values["period_to"] if SOURCES[values["source"]].get("period") else None, values["fetched_at"])
    row = {k: values[k] for k in ("client_id", "source", "subject", "data", "period_from", "period_to", "fetched_at")}
    row.update(day=day, grain=history_grain(values["source"]), origin="observed")
    db.execute(insert(SiteMetricHistory).values(**row).on_conflict_do_update(
        constraint="uq_site_metric_history_day",
        set_={k: row[k] for k in ("data", "period_from", "period_to", "fetched_at", "origin")},
        # наблюденное заменяет догруженное за тот же день всегда, наблюденное наблюденное только более поздним сбором
        where=(SiteMetricHistory.origin == "backfilled") | (SiteMetricHistory.fetched_at <= row["fetched_at"])))
    cutoff = now().astimezone(MSK).date() - timedelta(days=HISTORY_DAYS)
    db.execute(delete(SiteMetricHistory).where(SiteMetricHistory.client_id == values["client_id"],
                                               SiteMetricHistory.source == values["source"],
                                               SiteMetricHistory.day < cutoff))


def _remember_safely(db: Session, values: dict) -> None:
    """История не должна мешать нынешним числам: ошибка записи точки откатывает только ее (вложенная точка
    сохранения), в журнал идут имя источника и класс ошибки, без значений (решение 110)."""
    inner = db.begin_nested()
    try:
        _remember(db, values)
        inner.commit()
    except Exception:  # noqa: BLE001 - точка истории не должна ронять запись чисел сборщика
        inner.rollback()
        log.warning("история чисел: точка %s не записана (%s)", values["source"], type(sys.exc_info()[1]).__name__)


# точки сбора, а не истории сервиса: у вторых нет чисел по статьям, и масштаб истории со сводкой не сверен (Issue #940)
COLLECTED = SiteMetricHistory.origin == "observed"


def remember_past(factory, client_id, source: str, subject: str, days: dict, fetched_at: datetime) -> int:
    """Точки прошлых дней источника без периода (состояние на день) из истории самого сервиса (Issue #940): {день:
    {числа}}, происхождение backfilled. Точка сбора (observed) не затирается никогда: в ней больше чисел. Чего сервис
    за прошлый день не знает, того в точке нет, нуля нет; день с невозможным числом пропускается. Эти точки только для
    графика: сравнения и выводы строятся по точкам сбора (COLLECTED). Отдельная транзакция: сбой не трогает нынешние
    числа, в журнал идет только класс ошибки. Возвращает, сколько дней записано."""
    rows = []
    for day, data in days.items():
        try:
            clean = _clean(source, data)
        except MetricError:
            continue
        rows.append({"client_id": client_id, "source": source, "subject": norm_subject(subject), "day": day,
                     "grain": "snapshot", "origin": "backfilled", "data": clean, "period_from": None,
                     "period_to": None, "fetched_at": fetched_at})
    if not rows:
        return 0
    with factory() as db:
        try:
            stmt = insert(SiteMetricHistory).values(rows)
            done = db.scalars(stmt.on_conflict_do_update(
                constraint="uq_site_metric_history_day",
                set_={k: getattr(stmt.excluded, k) for k in ("data", "fetched_at")},
                where=(SiteMetricHistory.origin == "backfilled")
                & (SiteMetricHistory.fetched_at <= stmt.excluded.fetched_at)).returning(SiteMetricHistory.id)).all()
            db.commit()
            return len(done)
        except Exception:  # noqa: BLE001 - прошлые дни не должны ронять сбор
            db.rollback()
            log.warning("история чисел: прошлые дни %s не записаны (%s)", source, type(sys.exc_info()[1]).__name__)
            return 0


def _finish(db: Session, savepoint, written: bool) -> bool:
    """Записано: фиксируем сессию. Отброшено: возврат к точке сохранения, чтобы не держать блокировку строки
    (INSERT ... ON CONFLICT блокирует строку, даже если условие обновления ложно); остальное в сессии не трогаем."""
    if written:
        savepoint.commit()
        db.commit()
    else:
        savepoint.rollback()
    return written


def record(db: Session, client_id, source: str, subject: str, data: dict, period_from: datetime | None = None,
           period_to: datetime | None = None, fetched_at: datetime | None = None,
           attempted_at: datetime | None = None) -> bool:
    """Записать свежие числа источника (заменяет прежние целиком). Вызывает сборщик, не клиент.
    Легшая запись добавляет и точку истории по дням (site_metric_history, Issue #602): одна точка записи для всех
    сборщиков, сами сборщики про историю не знают.

    subject: объект измерения (см. subject_of), приводится к общему виду. Время только с поясом (datetime).
    fetched_at: когда получены числа; attempted_at: когда начался прогон (по умолчанию fetched_at, не позже него).
    Источникам с периодом (search, goals) нужны оба края, конец периода не позже fetched_at плюс запас.
    Возвращает False, если запись не легла, потому что в базе уже прогон новее: сборщик об этом должен знать.
    Сравнение с базой несимметрично, см. record_error и решение 78: прогоны одного клиента и источника не пересекаются.
    Сессия фиксируется (commit) только при записи; отброшенная запись откатывается к точке сохранения: блокировки
    строки она не держит, чужие незавершенные изменения сессии не трогает. Сборщик передает attempted_at (начало
    прогона); без него это fetched_at (у record_error без started_at: сейчас)."""
    if source not in SOURCES:
        raise MetricError("unknown_source")
    if not isinstance(subject, str) or not norm_subject(subject) or len(subject) > 300:
        raise MetricError("bad_subject")
    clean = _clean(source, data)
    if all(v is None for v in clean.values()):
        raise MetricError("no_numbers")  # пустая запись не «свежие данные»
    _check_consistency(source, clean)
    moment = now()
    _check_time(fetched_at, moment, FUTURE_SLACK)
    _check_time(period_to, moment, timedelta(days=1))
    _check_time(period_from, moment, timedelta(days=1))
    _check_time(attempted_at, moment, FUTURE_SLACK)
    if SOURCES[source].get("period") and (period_from is None or period_to is None):
        raise MetricError("period_required")
    if period_from and period_to and period_from > period_to:
        raise MetricError("bad_period")
    stamp = fetched_at or moment
    if period_to is not None and period_to > stamp + PERIOD_SLACK:
        raise MetricError("period_after_fetch")  # числа не могут быть за дни, которые еще не наступили к их получению
    started = attempted_at or stamp
    if started > stamp:
        raise MetricError("bad_attempt")  # прогон не мог начаться позже, чем получены его числа
    values = {"client_id": client_id, "source": source, "subject": norm_subject(subject), "status": "ok",
              "data": clean, "period_from": period_from, "period_to": period_to, "fetched_at": stamp, "error": None,
              "attempted_at": started}
    savepoint = db.begin_nested()  # отброшенная запись держала бы блокировку строки до конца транзакции сессии
    result = db.execute(insert(SiteMetric).values(**values).on_conflict_do_update(
        index_elements=[SiteMetric.client_id, SiteMetric.source],
        set_={k: v for k, v in values.items() if k not in ("client_id", "source")},
        where=_not_newer(started)).returning(SiteMetric.client_id))
    written = result.first() is not None  # строка вернулась: запись легла (не отброшена как более старая)
    if written:
        _remember_safely(db, values)  # история по дням (Issue #602): в той же транзакции, сбой ее не отменяет запись
    return _finish(db, savepoint, written)


def record_error(db: Session, client_id, source: str, subject: str, code: str,
                 started_at: datetime | None = None) -> bool:
    """Сбор не удался: прежние числа и их дата остаются (если объект измерения тот же), строка получает статус error
    с кодом из закрытого списка ERROR_CODES (иное становится «error»). started_at: когда начался прогон сборщика
    (по умолчанию сейчас). Запись ложится, если время строки в базе greatest(attempted_at, fetched_at) не позже
    started_at (при равенстве побеждает поздний вызов), иначе False. Сравнение несимметрично (решение 78): у входящей
    записи берется только начало прогона, у строки еще и дата получения чисел, поэтому при пересекающихся прогонах
    одного клиента и источника исход зависит от порядка записи; сборщик не запускает их одновременно. Повтор той же
    записи может вернуть False, если attempted_at < fetched_at. Commit только при записи; закрывать или фиксировать
    сессию после вызова должен сборщик (после отброшенной записи она остается в транзакции без блокировок)."""
    if source not in SOURCES:
        raise MetricError("unknown_source")
    if not isinstance(subject, str) or not norm_subject(subject) or len(subject) > 300:
        raise MetricError("bad_subject")
    code = code if isinstance(code, str) and code in ERROR_CODES else "error"
    moment = now()
    _check_time(started_at, moment, FUTURE_SLACK)
    stamp = started_at or moment
    subj = norm_subject(subject)
    values = {"client_id": client_id, "source": source, "subject": subj, "status": "error", "error": code,
              "fetched_at": stamp, "attempted_at": stamp}
    same = SiteMetric.subject == subj
    savepoint = db.begin_nested()
    result = db.execute(insert(SiteMetric).values(**values).on_conflict_do_update(
        index_elements=[SiteMetric.client_id, SiteMetric.source],
        set_={"status": "error", "error": code, "subject": subj,
              "data": case((same, SiteMetric.data), else_=None),  # объект сменился: прежние числа не его
              "period_from": case((same, SiteMetric.period_from), else_=None),
              "period_to": case((same, SiteMetric.period_to), else_=None),
              "fetched_at": case((same, SiteMetric.fetched_at), else_=stamp),  # дата данных, не попытки
              "attempted_at": stamp},
        where=_not_newer(stamp)).returning(SiteMetric.client_id))
    written = result.first() is not None  # строка вернулась: запись легла (не отброшена как более старая)
    return _finish(db, savepoint, written)


# ---------- ответ ----------

def _iso(value):
    if value is None:
        return None
    if isinstance(value, str):
        return value
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.isoformat()


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _source(key: str, title: str, origin: str, status: str, **over) -> dict:
    base = {"key": key, "title": title, "origin": origin, "status": status, "reason": None, "note": None,
            "observed_at": None, "period": None, "items": []}
    base.update(over)
    return base


def _old(moment: datetime, days: int) -> bool:
    return now() - _aware(moment) > timedelta(days=days)


def data_old(spec: dict, row: SiteMetric) -> bool:
    """Данные источника устарели: давно не собирали (fetched_at) или сами числа давние (period_to). У источников с
    периодом (search, goals, Google) period_to это последний день периода; у indexing без периода это дата последнего
    реального наблюдения (последний ненулевой день истории), а не день запроса: свежий ответ с застывшей историей
    источник свежим не делает (Issue #607, docs/CABINET.md)."""
    return _old(row.fetched_at, spec["fresh_days"]) or bool(
        row.period_to is not None and _old(row.period_to, spec["fresh_days"] + PERIOD_LAG_DAYS))


def history_stalled(spec: dict, row: SiteMetric) -> bool:
    """Сбор свежий, а последнее реальное наблюдение Вебмастера давнее: история застыла (или сайт выпал из поиска).
    Только источники Вебмастера без периода (indexing): у остальных period_to это край нашего окна, и давний край
    значит отставание данных, а не застой (их статус и допуск в срез прежние)."""
    return (spec["needs"] == "webmaster" and not spec.get("period") and row.period_to is not None
            and not _old(row.fetched_at, spec["fresh_days"]) and data_old(spec, row))


def _probe_source(site: Site | None, db: Session, client_id) -> dict:
    title, origin = "Проверка сайта", "Проба Echo AI"
    if site is None:
        return _source("probe", title, origin, "no_data", reason="site_missing")
    view = site_check.last(db, client_id)
    if view is None:
        return _source("probe", title, origin, "no_data", reason="not_checked_yet")
    if (view.get("url") or "").rstrip("/").lower() != site.url.rstrip("/").lower():
        return _source("probe", title, origin, "no_data", reason="other_site")  # проба прежнего адреса
    observed = view.get("checked_at")
    if view.get("status") != "ok":
        return _source("probe", title, origin, "no_data", reason="site_unreachable", note=view.get("reason"),
                       observed_at=_iso(observed))
    engine = view.get("engine")
    counters = view.get("counters") or {}
    chosen = str(site.metrika_counter_id) if site.metrika_counter_id else None
    kind = counters.get("status")
    if kind == "found" and chosen in (counters.get("inactive") or []):
        match = ("Номер выбранного счетчика есть в коде, но работающего скрипта с ним не видно: "
                 "установка не подтверждена")
    elif kind == "found":
        match = "Счетчик в коде главной совпадает с выбранным" if chosen in (counters.get("ids") or []) else (
            "В коде главной другой счетчик" if chosen else "Счетчик найден, в кабинете не выбран")
    elif kind == "not_in_html":
        match = "В коде главной не найден (скрипты и теги-менеджеры не читались)"
    elif kind == "not_determined":
        match = "Определить не удалось (тег-менеджер или страница прочитана не полностью)"
    else:
        match = None
    items = [
        {"key": "engine", "label": "Платформа сайта", "value": None, "text": ENGINE_TEXT.get(engine), "unit": ""},
        {"key": "metrika_in_code", "label": "Метрика в коде главной", "value": None, "text": match, "unit": ""},
    ]
    stale = observed is None or _old(datetime.fromisoformat(str(observed).replace("Z", "+00:00")), PROBE_FRESH_DAYS)
    return _source("probe", title, origin, "stale" if stale else "ok", observed_at=_iso(observed), items=items)


def _connection_source(conn) -> dict:
    title, origin = "Подключение Яндекса", "Echo AI"
    if conn is None or conn.status == "revoked":
        return _source("connection", title, origin, "not_connected")
    if conn.status == "needs_action":
        return _source("connection", title, origin, "action_required", reason=conn.reason or "unknown",
                       observed_at=_iso(conn.checked_at))
    item = [{"key": "access", "label": "Доступ к Метрике и Вебмастеру", "value": None, "text": "Подключено",
             "unit": ""}]
    if conn.checked_at is None:
        return _source("connection", title, origin, "no_data", reason="not_checked_yet", items=item)
    if conn.check_result in ("expiring", "refresh_lost"):
        # токен скоро истечет и не продлился (expiring), либо Яндекс отклонил плановое обновление, пока токен еще
        # работает (refresh_lost, token_health): клиенту нужно подключиться заново, зеленым это не показываем
        return _source("connection", title, origin, "action_required", reason="token_expiring",
                       observed_at=_iso(conn.checked_at))
    if conn.check_result not in (None, "ok"):
        # последняя проверка не удалась (сеть, Яндекс, наш сбой): «работает» не утверждаем, статус клиента не менялся
        return _source("connection", title, origin, "error", reason="last_check_failed",
                       observed_at=_iso(conn.checked_at))
    stale = _old(conn.checked_at, CONNECTION_FRESH_DAYS)
    return _source("connection", title, origin, "stale" if stale else "ok", observed_at=_iso(conn.checked_at),
                   items=item)


def _webmaster_source(site: Site | None, conn, rights: str | None = None) -> dict:
    title, origin = "Права на сайт в Вебмастере", "Яндекс Вебмастер"
    if site is None:
        return _source("webmaster", title, origin, "no_data", reason="site_missing")
    if conn is None or conn.status == "revoked":
        return _source("webmaster", title, origin, "not_connected")
    if not site.webmaster_host_id:
        return _source("webmaster", title, origin, "no_data", reason="host_not_selected")  # проверять нечего
    v = wm.view(site)
    state = v["state"]
    if v["host_mismatch"]:
        return _source("webmaster", title, origin, "action_required", reason="host_mismatch")
    # последний сбор не смог читать сайт: «подтвержден» не утверждаем; своя причина проверки (not_started, failed)
    # точнее общего отказа, а «сайта нет в Вебмастере» точнее любой
    if rights == "host_missing" or (rights == "needs_confirm" and state not in ("not_started", "failed")):
        return _source("webmaster", title, origin, "action_required",
                       reason="verification_needed" if rights == "needs_confirm" else "host_not_found",
                       observed_at=v["checked_at"])
    if rights == "unavailable" and state != "yandex_error":
        return _source("webmaster", title, origin, "error", reason="yandex_error", observed_at=v["checked_at"])
    if state is None:
        return _source("webmaster", title, origin, "no_data", reason="not_checked_yet")
    observed = v["checked_at"]
    if state == "verified":
        if site.wm_checked_at is None:
            return _source("webmaster", title, origin, "no_data", reason="not_checked_yet")  # «в порядке» без даты нет
        stale = _old(site.wm_checked_at, 30)  # права меняются редко
        return _source("webmaster", title, origin, "stale" if stale else "ok", observed_at=observed,
                       items=[{"key": "verified", "label": "Права на сайт", "value": None, "text": "Подтверждены",
                               "unit": ""}])
    if state in ("not_started", "failed"):
        return _source("webmaster", title, origin, "action_required",
                       reason="verification_failed" if state == "failed" else "verification_needed",
                       note=v["fail_text"], observed_at=observed)
    if state == "checking":
        return _source("webmaster", title, origin, "pending", reason="verification_running", observed_at=observed)
    return _source("webmaster", title, origin, "error", reason="yandex_error", observed_at=observed)


# Права на сайт в Вебмастере по последнему сбору (Issue #454, решение 132). Прогон клиента сначала читает права; отказ
# (403, сайта нет в Вебмастере, Яндекс не ответил) сборщик пишет в строки трех источников Вебмастера кодом сбоя. Отсюда
# кабинет берет честное состояние строки «Яндекс Вебмастер»: «Подключено» при отказе читать сайт было бы ложью.
WM_SOURCES = ("indexing", "search", "diagnostics")
# код сбоя сбора -> состояние прав в кабинете; порядок = что важнее показать, если у источников разные сбои
RIGHTS_FAILURES = {"forbidden": "needs_confirm", "not_found": "host_missing", "yandex_unavailable": "unavailable"}
RIGHTS_ANSWERS = frozenset({"forbidden", "not_found"})  # прямой ответ Яндекса о правах, остальные коды это сбой связи
# состояние, которое клиент или Яндекс выставил при проверке (wm.view) -> состояние прав в кабинете
RIGHTS_BY_STATE = {"verified": "ok", "not_started": "needs_confirm", "failed": "needs_confirm", "checking": "checking",
                   "yandex_error": "unavailable"}


def rights_refusals(db: Session, site: Site) -> dict[str, str]:
    """{источник: код отказа} последнего сбора по выбранному сайту Вебмастера. Отказ до нажатой позже проверки в
    кабинете (wm_checked_at) уже не действует."""
    if not site.webmaster_host_id:
        return {}
    checked = _aware(site.wm_checked_at) if site.wm_checked_at else None
    rows = db.scalars(select(SiteMetric).where(
        SiteMetric.client_id == site.client_id, SiteMetric.source.in_(WM_SOURCES), SiteMetric.status == "error",
        SiteMetric.subject == norm_subject(site.webmaster_host_id)))
    return {r.source: r.error for r in rows
            if r.error in RIGHTS_FAILURES and (checked is None or _aware(r.attempted_at) > checked)}


def webmaster_rights(db: Session, site: Site | None) -> str | None:
    """Состояние прав на выбранный сайт Вебмастера для кабинета: ok, needs_confirm (права не подтверждены или Яндекс
    не дал читать сайт), host_missing (сайта нет в Вебмастере), checking (Яндекс проверяет), unavailable (Яндекс не
    ответил). None: нет данных (сайт Вебмастера не выбран, чужой сайт или проверки еще не было), ничего не утверждаем.
    Свежее побеждает: отказ последнего сбора важнее прежнего «подтвержден», а нажатая позже проверка в кабинете
    важнее прежнего отказа (она записывает wm_checked_at)."""
    if site is None or not site.webmaster_host_id:
        return None
    view = wm.view(site)
    if view["host_mismatch"]:
        return None
    # «Яндекс не ответил» значит отказ проверки прав. У сайта с подтвержденными правами проверки в сборе нет
    # (rights() возвращает True до вызова Яндекса), поэтому там это сбой обычного чтения чисел: на права не влияет.
    verified = site.wm_state == "VERIFIED"
    seen = {code for code in rights_refusals(db, site).values() if not (verified and code == "yandex_unavailable")}
    for code, state in RIGHTS_FAILURES.items():
        if code in seen:
            return state
    return RIGHTS_BY_STATE.get(view["state"])


# что значит неудачное чтение карты на сайте клиента: (статус источника, причина)
SITEMAP_SEND_COMMON = ("rate_limited", "token_rejected", "yandex_unavailable")
SITEMAP_READ_FAILS = {
    "not_found": ("action_required", "sitemap_not_found"),
    "empty": ("action_required", "sitemap_empty"),
    "unreadable": ("error", "sitemap_unreadable"),
    "site_unreachable": ("error", "sitemap_site_unreachable"),
    "timeout": ("error", "timeout"),  # чтение карты не уложилось в предел времени клиента (Issue #523)
}


def _sitemap_source(db: Session, client_id, site: Site | None, conn) -> dict:
    """Карта сайта в Вебмастере (Issue #36): что прочитали на сайте клиента и ушла ли она в Вебмастер. Строка wm_sync
    пишется только сборщиком; нет строки или она про другой сайт Вебмастера = «нет данных»."""
    title, origin = FIXED_TITLES["sitemap"], "Яндекс Вебмастер"
    if site is None:
        return _source("sitemap", title, origin, "no_data", reason="site_missing")
    if conn is None or conn.status == "revoked":
        return _source("sitemap", title, origin, "not_connected")
    if not site.webmaster_host_id:
        return _source("sitemap", title, origin, "no_data", reason="host_not_selected")
    row = db.get(WmSync, client_id)
    if row is None or row.read_status is None or norm_subject(row.host_id) != norm_subject(site.webmaster_host_id):
        return _source("sitemap", title, origin, "no_data", reason="not_collected_yet")
    if conn.status == "needs_action":
        return _source("sitemap", title, origin, "action_required", reason=conn.reason or "unknown")
    read = row.read_status
    observed = _iso(row.read_at)  # последнее удачное чтение; у карты, которую не нашли, может быть пусто
    items = []
    if row.read_at is not None and row.sitemap_url:
        items.append({"key": "sitemap_url", "label": "Карта сайта", "value": None, "text": row.sitemap_url,
                      "unit": ""})
        items.append({"key": "sitemap_urls", "label": "Адресов в карте", "value": row.sitemap_urls, "text": None,
                      "unit": "шт."})
    if read != "ok":
        status, reason = SITEMAP_READ_FAILS.get(read, ("error", "error"))
        return _source("sitemap", title, origin, status, reason=reason, observed_at=observed, items=items)
    sent = row.submit_status
    if sent == "permission_missing" and row.submit_hash and row.submit_hash == row.sitemap_hash:
        # эту карту Яндекс уже принял или знал, право на запись потом отозвали: новой карты пока нет
        sent = "ok" if row.submitted_at is not None else "known"
    if sent == "known" or (sent == "ok" and row.submitted_at is not None):
        note = None
        if row.submitted_at is not None:
            items.append({"key": "submitted_at", "label": "Отправлена в Вебмастер (UTC)", "value": None,
                          "text": _aware(row.submitted_at).strftime("%d.%m.%Y"), "unit": ""})
        if sent == "known":  # карта есть в списках Вебмастера
            note = "Яндекс уже знает эту карту сайта, отправлять ее не нужно."
        elif row.sitemap_hash != row.submit_hash:
            note = ("Карта изменилась после отправки: при ближайшем сборе проверим, знает ли ее Яндекс, и при "
                    "необходимости отправим снова, не чаще раза в сутки.")
        stale = row.read_at is None or _old(row.read_at, SITEMAP_FRESH_DAYS)
        return _source("sitemap", title, origin, "stale" if stale else "ok", observed_at=observed, items=items,
                       note=note)
    if sent == "permission_missing" and sm.may_send(conn):
        sent = None  # право появилось после прошлого сбора: отправит ближайший
    if sent == "permission_missing":
        return _source("sitemap", title, origin, "no_data", reason="sitemap_permission_missing", observed_at=observed,
                       items=items)
    if sent == "unknown":  # попытка занята, исход не записан: идет прямо сейчас или процесс прервался
        return _source("sitemap", title, origin, "pending", reason="sitemap_send_unknown", observed_at=observed,
                       items=items)
    if sent is None:
        return _source("sitemap", title, origin, "no_data", reason="sitemap_not_sent_yet", observed_at=observed,
                       items=items)
    # остальные отказы (403, 409, незнакомый код) говорят о карте, а не о числах: общий текст сбоя сбора не подходит
    return _source("sitemap", title, origin, "error",
                   reason=sent if sent in SITEMAP_SEND_COMMON else "sitemap_send_failed",
                   observed_at=observed, items=items)


def _check_row(spec: dict, row: SiteMetric) -> None:
    """Глубокая защита при чтении: строку мог записать не record() (ручная правка, старый код, ошибка сборщика)."""
    if row.status not in ("ok", "error"):
        raise MetricError("bad_status")
    if row.status == "ok":
        if row.error is not None:
            raise MetricError("ok_with_error")
        if _aware(row.fetched_at) > now() + FUTURE_SLACK:
            raise MetricError("future_date")  # «свежее» навсегда: такая дата никогда не устареет
        if spec.get("period") and (row.period_from is None or row.period_to is None
                                   or _aware(row.period_to) > _aware(row.fetched_at) + PERIOD_SLACK):
            raise MetricError("bad_period")
        if row.period_from is not None and row.period_to is not None and row.period_from > row.period_to:
            raise MetricError("bad_period")


def _google_gate(key: str, spec: dict, site: Site, gconn) -> dict | None:
    """Google (Issue #335): ответ источника, если числа показывать нельзя; None = можно читать строку site_metric.
    Нет подключения, нужно действие, нет выданного права, не выбран сайт или ресурс: «нет данных» или «нужно действие»,
    не ошибка и не ноль. Токены и права читает только connection (их выдает клиент в Google)."""
    title, origin = spec["title"], spec["origin"]
    if gconn is None or gconn.status == "revoked":
        return _source(key, title, origin, "no_data", reason="google_not_connected")
    if gconn.status == "needs_action":
        return _source(key, title, origin, "action_required", reason="google_" + (gconn.reason or "unknown"),
                       observed_at=_iso(gconn.checked_at))
    if GOOGLE_NEEDS[spec["needs"]] not in go.granted_set(gconn.scopes):
        return _source(key, title, origin, "no_data", reason="google_scope_not_granted")
    if subject_of(key, site) is None:
        return _source(key, title, origin, "no_data",
                       reason="gsc_not_selected" if spec["needs"] == "google_gsc" else "ga4_not_selected")
    return None


def gsc_closed(site: Site | None, gconn) -> str | None:
    """Почему числа Search Console клиента читать и показывать нельзя (код) или None. Одно правило для статей, страниц
    и результатов работы."""
    if gconn is None or gconn.status == "revoked":
        return "not_connected"
    if gconn.status != "active":
        return "action_required"
    if go.GSC_SCOPE not in go.granted_set(gconn.scopes):
        return "no_permission"
    if site is None or not site.gsc_site_url:
        return "no_site"
    return None


# Сервис ответил без строк за период (отметка проверки no_rows): причина на экране по источнику (решение 876)
NO_ROWS_REASON = {"goals": "metrika_no_visits", **{k: "google_no_rows" for k in GOOGLE_KEYS}}
NO_ROWS_LAST = {"goals": "Последняя проверка Метрики (%s) визитов за период не нашла: показаны прежние числа с их "
                         "датой.",
                **{k: "Последняя проверка Google (%s) строк не вернула: показаны прежние числа с их датой."
                   for k in GOOGLE_KEYS}}


def _no_rows(key: str, spec: dict, row: SiteMetric, has_data: bool, common: dict) -> dict:
    """Сервис ответил без строк за период (Google без строк, Метрика без единого визита за окно): проверка была (дата
    в note), числа нет. Это не сбой и не ноль. Без прежних чисел: «нет данных» с причиной NO_ROWS_REASON
    (google_no_rows, metrika_no_visits). С прежними: они показаны со своей датой, свежесть по ним (устареют сами),
    в note сказано, что последняя проверка вернула пустой ответ."""
    title, origin = spec["title"], spec["origin"]
    checked = _aware(row.attempted_at).astimezone(UTC).strftime("%d.%m.%Y")
    if key == "goals" and not (isinstance(row.data, dict) and (row.data.get("visits") or 0) > 0):
        has_data = False  # прежний 0 визитов (код до решения 876 писал его числом) это тоже «визитов не зафиксировано»
    if not has_data:
        return _source(key, title, origin, "no_data", reason=NO_ROWS_REASON[key], note="Проверено: " + checked)
    old = data_old(spec, row)
    # note общий у источника (примечание отдельного замера) и свой у пустого ответа: передаются одним словарем, иначе
    # TypeError «два значения note» превращал источник в error/internal; оба примечания сохраняются
    over = dict(common)
    own = NO_ROWS_LAST[key] % checked
    over["note"] = own if not common.get("note") else "%s %s" % (own, common["note"])
    return _source(key, title, origin, "stale" if old else "ok", **over)


def _not_ready(key: str, spec: dict, row: SiteMetric, has_data: bool, common: dict) -> dict:
    """Яндекс ответил, что данных по сайту в Вебмастере еще нет (сайт недавно добавлен или не попал в поиск): это «нет
    данных» с причиной, а не сбой. Прежние числа, если были, показаны со своей датой, причина остается: сайт с числами,
    которого больше нет в поиске, не «все в порядке»."""
    title, origin = spec["title"], spec["origin"]
    checked = _aware(row.attempted_at).astimezone(UTC).strftime("%d.%m.%Y")
    if not has_data:
        return _source(key, title, origin, "no_data", reason=row.error, note="Проверено: " + checked)
    own = "При последней проверке %s Яндекс новых данных по сайту не дал: показаны прежние числа." % checked
    over = dict(common, note=own if not common.get("note") else "%s %s" % (own, common["note"]))
    return _source(key, title, origin, "stale", reason=row.error, **over)


def goals_for_capture(site: Site, data: dict) -> dict:
    """Числа источника goals для исходного среза (решение 85): без прежнего goal_reaches и без заявок, которых кабинет
    не показывает (цели не выбраны или число посчитано по другому набору). Заявки вместе с отпечатком набора целей
    остаются, чтобы «до» и «после» сравнивались только при том же наборе."""
    if not isinstance(data, dict):
        return data  # непонятное содержимое не разбираем: add_item откажет с кодом, а не упадет срез целиком
    stored = {k: v for k, v in data.items() if k not in LEGACY_METRICS["goals"]}
    shown, _ = _lead_numbers(site, stored)
    if shown.get("leads") is None:
        shown.pop("leads_set", None)
        shown["leads"] = None
    return {k: v for k, v in shown.items() if v is not None or k == "leads"}


def public_metrics(key: str) -> list:
    """Числа источника, которые уходят в ответ кабинета: без служебных (отпечаток набора целей)."""
    return [m for m in SOURCES[key]["metrics"] if m[0] not in INTERNAL_METRICS.get(key, ())]


def history_values(key: str, site: Site | None, values: dict) -> dict:
    """Числа точки истории для ответа: без служебных; заявки только если точка посчитана по нынешнему набору целей
    (иначе ряд склеил бы заявки по разным наборам: null = «нет данных», не ноль)."""
    if key == "goals":
        had = "leads" in values
        if site is None:
            values = dict(values, leads=None)  # набор целей неизвестен: заявки не показываем
        else:
            values, _ = _lead_numbers(site, values)
        if not had:
            values.pop("leads", None)
    return {k: v for k, v in values.items() if k not in INTERNAL_METRICS.get(key, ())}


def _lead_numbers(site: Site, data: dict) -> tuple[dict, dict]:
    """Заявки источника goals для показа (Issue #603). Число заявок показывается, только если выбраны цели и число
    посчитано по тому же набору (отпечаток leads_set совпал с текущим выбором): после смены выбора число прежнего набора
    не показывается до следующего сбора. Возвращает (числа, тексты вместо чисел): без выбора «цели заявок не выбраны»,
    не сумма всех целей и не ноль."""
    ids = lead_goals.chosen(site)
    fp = lead_goals.fingerprint(ids)
    out = dict(data)
    if fp is None:
        out["leads"] = None
        return out, {"leads": LEADS_NOT_CHOSEN}
    if data.get("leads") is None or data.get("leads_set") != fp:
        out["leads"] = None
        return out, {"leads": leads_no_data(site)}
    return out, {}


def leads_no_data(site: Site | None) -> str:
    """Почему нет числа заявок при выбранных целях: что делать, зависит от того, кто их выбрал."""
    return LEADS_NO_DATA_AUTO if lead_goals.state(site) == lead_goals.AUTO else LEADS_NO_DATA


def gate(key: str, site: Site | None, conn, gconn=None) -> dict | None:
    """Ответ источника, если его числа показывать нельзя (нет сайта, нет подключения или права, не выбран объект);
    None = можно читать числа. Одно правило для «Здоровья сайта» и для истории по дням (metric_history)."""
    spec = SOURCES[key]
    title, origin = spec["title"], spec["origin"]
    if site is None:
        return _source(key, title, origin, "no_data", reason="site_missing")
    needs = spec["needs"]
    if needs in GOOGLE_NEEDS:
        closed = _google_gate(key, spec, site, gconn)
        if closed is not None:
            return closed
    if needs in ("webmaster", "metrika") and (conn is None or conn.status == "revoked"):
        return _source(key, title, origin, "not_connected")
    if needs == "webmaster" and not site.webmaster_host_id:
        return _source(key, title, origin, "no_data", reason="host_not_selected")
    if needs == "metrika" and not site.metrika_counter_id:
        return _source(key, title, origin, "no_data", reason="counter_not_selected")
    return None


def _first_collect_keys(client_id) -> frozenset:
    from echo_api import first_collect  # first_collect импортирует сборщики, а они этот модуль

    return first_collect.collecting_keys(client_id)


def _diagnostics_silence(db: Session, client_id, site: Site | None) -> str | None:
    """Диагностика собрана, а чисел нет: сборщик не пишет строку, когда нуля мы не знаем. По снимку того же сайта:
    diagnostics_not_checked (Яндекс не проверил ни одного пункта) или diagnostics_partial (часть проверил, проблем
    среди них нет, остальное неизвестно). None: снимка нет, диагностика и правда не собиралась."""
    snap = db.scalar(select(WmSnapshot).where(WmSnapshot.client_id == client_id, WmSnapshot.kind == "diagnostics"))
    if site is None or snap is None or snap.host_id != site.webmaster_host_id or not isinstance(snap.items, dict):
        return None
    rows = snap.items.get("problems")
    if not isinstance(rows, list):
        return None
    checked = any(isinstance(r, dict) and r.get("state") in ("PRESENT", "ABSENT") for r in rows)
    return "diagnostics_partial" if checked else "diagnostics_not_checked"


def _stored_source(db: Session, client_id, key: str, site: Site | None, conn, gconn=None) -> dict:
    spec = SOURCES[key]
    title, origin = spec["title"], spec["origin"]
    closed = gate(key, site, conn, gconn)
    if closed is not None:
        return closed
    needs = spec["needs"]
    yandex = needs in ("webmaster", "metrika")
    row = db.get(SiteMetric, (client_id, key))
    if (row is None or row.subject != subject_of(key, site)) and key in _first_collect_keys(client_id):
        # первый сбор этого источника идет сейчас (first_collect): «собираем», а не «чисел нет до завтра»
        return _source(key, title, origin, "pending", reason="first_collect")
    if row is None or row.subject != subject_of(key, site):  # во втором случае числа прежнего сайта или счетчика
        silence = _diagnostics_silence(db, client_id, site) if key == "diagnostics" else None
        return _source(key, title, origin, "no_data",
                       reason=silence or ("not_collected_yet" if row is None else "subject_changed"))
    try:
        if row.data is not None and not isinstance(row.data, dict):
            raise MetricError("unknown_key")  # не словарь (ручная правка, старый код): «нет данных», не сбой страницы
        stored = {k: v for k, v in (row.data or {}).items() if k not in LEGACY_METRICS.get(key, ())}
        data = _clean(key, stored)
        _check_row(spec, row)
    except MetricError:
        # испорченные числа не показываем: лучше «нет данных», чем неверное число; статус не «свежо»
        return _source(key, title, origin, "error", reason="data_unreadable")
    texts = {}
    if key == "goals":
        data, texts = _lead_numbers(site, data)
    shown = [m for m in spec["metrics"] if m[0] not in INTERNAL_METRICS.get(key, ())]
    if row.status == "ok" and all(data.get(m[0]) is None for m in shown):
        return _source(key, title, origin, "no_data", reason="no_numbers")
    items = [
        {"key": k, "label": label, "value": data.get(k), "text": texts.get(k), "unit": unit}
        for k, label, unit, _i, _lo, _hi in shown
    ]
    period = None
    if row.period_from and row.period_to:
        period = {"from": _iso(row.period_from), "to": _iso(row.period_to)}
    # fetched_at у строки со сбоем без прежних чисел это время неудачной попытки, а не данных
    has_data = bool(row.data)
    common = {"observed_at": _iso(row.fetched_at) if has_data else None, "period": period,
              "items": items if has_data else []}
    if key == "indexing" and (data.get("articles_not_in_search_14d") or 0) > 0 and has_data:
        # сигнал (Issue #36): статьи, опубликованные больше 14 дней назад, Яндекс в поиске не показывает
        common["note"] = ("Есть статьи, которых нет в поиске Яндекса дольше %d дней. Это повод проверить страницу и "
                          "карту сайта, а не доказанная ошибка: показывать ли страницу, решает Яндекс." % LATE_DAYS)
    if key == "google_genai" and has_data:
        common["note"] = GENAI_NOTE
    if yandex and conn is not None and conn.status == "needs_action":
        return _source(key, title, origin, "action_required", reason=conn.reason or "unknown", **common)
    if row.status == "error" and row.error == "no_rows" and key in NO_ROWS_REASON:
        return _no_rows(key, spec, row, has_data, common)
    if row.status == "error" and row.error in WM_NOT_READY:
        return _not_ready(key, spec, row, has_data, common)
    if row.status == "error":
        code = row.error if row.error in ERROR_CODES else "error"  # в базе мог оказаться текст: наружу только код
        return _source(key, title, origin, "error", reason=code, **common)
    # устарели и сами сборы, и данные: период, закончившийся давно, не «свежий» даже при недавнем сборе
    if history_stalled(spec, row):
        # Яндекс отвечает, но нового ненулевого наблюдения нет: так выглядит застывшая история (Issue #607). Отличить ее
        # от сайта, у которого просто нет показов, мы не можем, поэтому пишем оба объяснения и дату
        stalled = ("В истории Яндекса по этому сайту нет новых данных после %s. Это застывшая история Яндекса или "
                   "сайт перестал показываться в поиске: отличить одно от другого мы не можем."
                   % _aware(row.period_to).strftime("%d.%m.%Y"))
        common["note"] = (common["note"] + " " + stalled) if common.get("note") else stalled
        return _source(key, title, origin, "stale", reason="history_stalled", **common)
    return _source(key, title, origin, "stale" if data_old(spec, row) else "ok", **common)


def hide_google_numbers(source: dict) -> dict:
    """Режим «поддержка»: у источников Google числа, период и дата убираются (остаются статус и причина). Данные
    Search Console и GA4 и факт «Google не вернул строк» с датой проверки видит только клиент. Прочие источники
    возвращаются как есть."""
    if source.get("key") not in GOOGLE_KEYS:
        return source
    out = dict(source, items=[], period=None, observed_at=None, note=None)
    if source.get("items") or source.get("reason") == "google_no_rows":  # числа или факт проверки: скрыты, объясняем
        out.update(status="no_data", reason="support_hidden")
    return out


def timed_out(e: BaseException) -> bool:
    """База прервала запрос по времени (statement_timeout). Для отчета это не «данных нет»: готовый отчет сам не
    пересобирается, поэтому прерванная сборка отменяется целиком и повторяется следующим запуском."""
    return getattr(getattr(e, "orig", None), "sqlstate", None) == "57014"


def build(db: Session, client_id, nested: bool = False) -> dict:
    """Ответ GET /api/site/health. Каждый источник собирается отдельно: исключение одного не трогает остальные.
    nested=True (недельный отчет, Issue #719): сбой источника откатывает только свою точку сохранения, а не всю
    транзакцию вызывающего (иначе откат снимал бы его блокировку и снимок REPEATABLE READ)."""
    site = db.scalar(select(Site).where(Site.client_id == client_id))
    conn = conns.get(db, client_id)
    try:
        with db.begin_nested() if nested else contextlib.nullcontext():
            gconn, gerr = conns.get(db, client_id, provider=conns.GOOGLE), False
    except Exception as e:  # noqa: BLE001 - чтение подключения Google не должно ронять Яндекс и пробу; значения не пишем
        if nested and timed_out(e):
            raise
        log.warning("здоровье сайта: подключение Google не прочитано (%s)", type(sys.exc_info()[1]).__name__)
        if not nested:
            db.rollback()
        gconn, gerr = None, True

    def stored(k):
        if gerr and k in GOOGLE_KEYS:
            raise RuntimeError("google_connection")  # станет «internal» только у источников Google
        return _stored_source(db, client_id, k, site, conn, gconn)

    makers = [
        ("probe", lambda: _probe_source(site, db, client_id)),
        ("connection", lambda: _connection_source(conn)),
        ("webmaster", lambda: _webmaster_source(site, conn, webmaster_rights(db, site))),
        ("sitemap", lambda: _sitemap_source(db, client_id, site, conn)),
        *[(k, lambda k=k: stored(k)) for k in SOURCES],
    ]
    site_url = site.url if site else None  # до цикла: откат в одном источнике не должен ронять весь ответ
    sources = []
    for key, make in makers:
        try:
            with db.begin_nested() if nested else contextlib.nullcontext():
                sources.append(make())
        except Exception as e:  # noqa: BLE001 - один источник не должен ронять страницу; значения в журнал не пишем
            if nested and timed_out(e):
                raise
            log.warning("здоровье сайта: источник %s не собран (%s)", key, type(sys.exc_info()[1]).__name__)
            if not nested:
                db.rollback()
            title = SOURCES[key]["title"] if key in SOURCES else FIXED_TITLES[key]
            sources.append(_source(key, title, "", "error", reason="internal"))
    return {"generated_at": _iso(now()), "site": site_url, "sources": sources}
