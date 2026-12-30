"""Сборщик чисел Google для «Здоровья сайта» (Issue #335, решение 110): `python -m echo_api.google_metrics`.

Что собирается (раз в сутки, отдельно от сборщиков Яндекса; в site_metric два источника):
- google_search: показы, клики, CTR (в процентах), средняя позиция из Search Console по `site.gsc_site_url`;
- google_genai: показы, клики, CTR генеративного поиска (AI Overviews, AI Mode) из Search Console, метод
  gsc_generative_totals (scope=generativeAi, Issue #605), тот же `site.gsc_site_url`; с google_search не складывается,
  позиции нет;
- google_traffic: сеансы и пользователи GA4 по `site.ga4_property_id`.
Числа за 28 дней: Search Console до даты «сегодня минус 3 дня» (окончательные данные приходят с задержкой), GA4 до
«вчера». Период и дата получения пишутся вместе с числами, Яндекс и Google в одно число не складываются.

Правила:
- токены берутся тем же путем, что у проверки живости (connections.access и connections.refresh, расшифровка и
  обновление под блокировкой строки); вызовы Google только методы gsc_totals, gsc_generative_totals,
  gsc_brand_split и ga4_totals (белый список, #434);
- права читаются из connection.scopes: нет права на сервис, не выбран сайт или ресурс, нет подключения или оно в
  «нужно действие» это «нет данных», строка site_metric не пишется и ошибкой не считается;
- нет строк в ответе Google = «нет данных»: ноль не пишется; пишется только отметка проверки (код no_rows, без
  чисел, на экране не сбой), экран говорит «Google пока не вернул данных за период» с датой проверки; прежние числа
  того же объекта остаются со своей датой;
- строка с нулем показов (так Search Console отвечает за ресурс без показов, решение 876) это нули Google: показы и
  клики 0, а CTR и средней позиции нет (None, не 0 и не первое место), а не сбой проверки чисел; при показах больше 0
  позиция обязательна и не меньше 1, иначе ответ непонятен (google_api.gsc_row, search_numbers);
- сбой пишется кодом из закрытого списка site_health.ERROR_CODES (без текста ответа и без токенов); прежние числа и
  их дата остаются. Статус подключения collector не решает: «нужно действие» ставит только проверка живости
  (token_health) и отказ в обновлении токена; 401 от API у сборщика один раз приводит к обновлению токена и повтору;
- каждый клиент и каждый источник под своим try: сбой одного не отменяет остальных; Яндекс не затрагивается
  (отдельные источники, отдельная блокировка pg_advisory_lock, отдельный вызов из token_health.main под своим try).
Запускается из `token_health.main` после проверки подключений (тот же суточный таймер, unit-файл не менялся) и
отдельно как модуль. Без ключей приложения Google (выключатель) пропускается без ошибок.
"""
import logging
import sys
import time
from collections import Counter
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from echo_api import connections as conns
from echo_api import crypto, service_hold
from echo_api import google_api as ga
from echo_api import google_oauth as go
from echo_api import search_split as split
from echo_api import site_health as sh
from echo_api import yandex_oauth as y
from echo_api.collect_budget import CLIENT_LIMIT, Budget
from echo_api.collect_run import each_client, run_lock
from echo_api.models import Connection, Site, SiteMetric, now

log = logging.getLogger("echo_api.google_metrics")

LOCK_KEY = 335_000_335  # pg_advisory_lock: один сбор за раз (отдельно от token_health)
RUN_DEADLINE = 10 * 60  # секунд на сбор по умолчанию; остальные клиенты в следующий суточный прогон
PERIOD_DAYS = 28
LAG_DAYS = {"google_search": 3, "google_genai": 3, "google_traffic": 1}  # конец периода: сегодня минус столько дней


def _period(source: str, today: date) -> tuple[date, date]:
    end = today - timedelta(days=LAG_DAYS[source])
    return end - timedelta(days=PERIOD_DAYS - 1), end


def _midnight(day: date) -> datetime:
    return datetime(day.year, day.month, day.day, tzinfo=UTC)


def search_numbers(total: dict, position: bool) -> dict:
    """Строка Search Console (общий поиск или генеративный) в числах кабинета: CTR в процентах (Google отдает долю).
    Показов 0: Google прислал строку, в которой ничего не было (так он отвечает за ресурс без показов). Показы и клики
    это нули самого Google, а CTR и позиции без показов нет: None («нет данных»), а не 0 и не первое место (строку
    уже проверил google_api.gsc_row: при показах позиция есть и не меньше 1). Одно правило для итогов за период
    (сборщик) и для чисел по дням (metric_days)."""
    shows = total["impressions"]
    out = {"impressions": shows, "clicks": total["clicks"], "ctr": round(total["ctr"] * 100, 2) if shows > 0 else None}
    if position:
        pos = total.get("avg_position")
        out["avg_position"] = round(pos, 2) if shows > 0 and pos is not None else None
    return out


def _fetch(api, source: str, token: str, subject: str, start: str, end: str, domain=None):
    """Одно чтение числами (белый список: gsc_totals, ga4_totals). None = нет строк."""
    if source == "google_search":
        total = api.gsc_totals(token, subject, start, end)
        return None if total is None else search_numbers(total, position=True)
    if source == "google_genai":
        total = api.gsc_generative_totals(token, subject, start, end)
        return None if total is None else search_numbers(total, position=False)
    total = api.ga4_totals(token, subject, start, end, **({"domain": domain} if domain else {}))
    return None if total is None else {"sessions": total["sessions"], "users": total["users"]}


def _plan(db: Session, client_id) -> tuple[dict, object] | None:
    """(объекты измерения по источникам, id подключения) или None: нечего собирать (только выбранное и разрешенное)."""
    site = db.scalar(select(Site).where(Site.client_id == client_id))
    conn = conns.get(db, client_id, provider=conns.GOOGLE)
    if site is None or conn is None or conn.status != "active":
        return None  # нет сайта, подключения или «нужно действие»: числа не собираем
    granted = go.granted_set(conn.scopes)
    todo = {}
    for key in sh.GOOGLE_KEYS:
        if sh.GOOGLE_NEEDS[sh.SOURCES[key]["needs"]] not in granted:
            continue  # права нет: «нет данных», не ошибка
        subject = {"google_search": site.gsc_site_url, "google_genai": site.gsc_site_url,
                   "google_traffic": site.ga4_property_id}[key]
        if subject:
            todo[key] = subject
    return (todo, conn.id) if todo else None


def guard(db: Session, client_id, source: str, subject: str) -> bool:
    """Можно ли писать числа Google этого источника (Issue #502). Строка подключения блокируется до конца транзакции:
    «Отключить» (connections.revoke) ждет сборщика или, если успело раньше, сборщик видит отзыв и не пишет. Не пишем и
    когда выбор сайта или ресурса снят или изменен после начала сбора (после отключения выбор стерт). False: сессия
    откатывается, числа и отметка проверки не записываются."""
    conn = conns.get(db, client_id, lock=True, provider=conns.GOOGLE)
    if conn is None or conn.status == "revoked":
        db.rollback()
        return False
    column = {"google_search": Site.gsc_site_url, "google_genai": Site.gsc_site_url,
              "google_traffic": Site.ga4_property_id}[source]
    if db.scalar(select(column).where(Site.client_id == client_id)) != subject:
        db.rollback()
        return False
    return True


def _record_failure(db: Session, client_id, source: str, subject: str, code: str, started: datetime) -> None:
    sh.record_error(db, client_id, source, subject, code, started_at=started)


def collect_one(factory, client_id, gateway, api, today: date | None = None, budget: Budget | None = None) -> Counter:
    """Один клиент: оба источника. Возвращает счетчики исходов (ok, no_rows, error, skipped, client_timeout), без
    данных клиента. budget: время клиента (Issue #523, collect_budget); вышло до следующего источника: остальные не
    начинаются, у каждого из них остается прежняя строка (клиент считается один раз в client_timeout)."""
    counts = Counter()
    today = today or now().date()
    if service_hold.held_in(factory, client_id, service_hold.FULL):  # полная ступень остановки (#627): сбора нет
        counts["service_hold"] += 1
        return counts
    with factory() as db:
        plan = _plan(db, client_id)
        db.rollback()
    if plan is None:
        counts["skipped"] += 1
        return counts
    todo, conn_id = plan
    state = {}  # токен и его шифртекст между источниками одного клиента

    def token_for(db: Session) -> str:
        conn = db.get(Connection, conn_id, populate_existing=True)
        if conn is None or conn.status != "active":
            raise y.OAuthError("подключение не активно")
        state["domain"] = conn.delegated_domain
        state["token"], state["blob"] = conns.access(db, conn, gateway)
        db.rollback()  # между запросами к Google строка не держится
        return state["token"]

    def reload(db: Session) -> str:
        """401 от API: один раз обновить токен (если его не сменил другой процесс) и повторить."""
        conn = db.get(Connection, conn_id, populate_existing=True)
        if conn is None or conn.status != "active":
            raise y.OAuthError("подключение не активно")
        rejected = state["blob"]
        state["domain"] = conn.delegated_domain
        state["token"], state["blob"] = conns.refresh(db, conn, gateway, lambda c: c.access_token_enc == rejected)
        db.rollback()
        return state["token"]

    for source, subject in todo.items():
        if budget is not None and budget.expired():
            counts["client_timeout"] += 1
            break
        started = now()
        start, end = _period(source, today)
        with factory() as db:
            try:
                try:
                    token = state.get("token") or token_for(db)
                    try:
                        data = _fetch(api, source, token, subject, start.isoformat(), end.isoformat(), state["domain"])
                    except ga.ApiError as e:
                        if e.code != "token_rejected":
                            raise
                        token = reload(db)
                        data = _fetch(api, source, token, subject, start.isoformat(), end.isoformat(), state["domain"])
                except ga.ApiError as e:
                    db.rollback()
                    if not guard(db, client_id, source, subject):
                        counts["skipped"] += 1
                        continue
                    _record_failure(db, client_id, source, subject, e.code, started)
                    db.commit()
                    counts["error"] += 1
                    counts["error_" + (e.code if e.code in sh.ERROR_CODES else "error")] += 1
                    continue
                except conns.TemporaryError as e:  # сбой или отказ нашему приложению при обновлении токена
                    db.rollback()
                    if not guard(db, client_id, source, subject):
                        counts["skipped"] += 1
                        continue
                    _record_failure(db, client_id, source, subject, "app_unavailable" if e.app else "unavailable",
                                    started)
                    db.commit()
                    counts["error"] += 1
                    continue
                except crypto.KeyUnavailable:
                    db.rollback()
                    raise  # без ключа нечего расшифровывать: прогон останавливается целиком
                except crypto.CryptoError:
                    db.rollback()
                    if not guard(db, client_id, source, subject):
                        counts["skipped"] += 1
                        continue
                    _record_failure(db, client_id, source, subject, "error", started)
                    db.commit()
                    counts["error"] += 1
                    continue
                except y.OAuthError:
                    # отказ по существу: статус «нужно действие» уже поставило обновление токена, числа не пишем
                    db.rollback()
                    counts["skipped"] += 1
                    return counts
                if not guard(db, client_id, source, subject):
                    counts["skipped"] += 1  # отключено, пока шел запрос к Google: числа и отметка не записываются
                    continue
                if data is None:
                    # нет строк: «нет данных», не ноль и не сбой; пишется отметка проверки (код no_rows, без чисел),
                    # прежние числа того же объекта остаются со своей датой
                    _record_failure(db, client_id, source, subject, "no_rows", started)
                    db.commit()
                    counts["no_rows"] += 1
                    continue
                try:
                    written = sh.record(db, client_id, source, subject, data, period_from=_midnight(start),
                                        period_to=_midnight(end), fetched_at=now(), attempted_at=started)
                except sh.MetricError as e:
                    db.rollback()
                    log.warning("Google: числа %s не приняты (%s)", source, e)  # только код проверки, без чисел
                    if not guard(db, client_id, source, subject):
                        counts["skipped"] += 1
                        continue
                    _record_failure(db, client_id, source, subject, "bad_response", started)
                    db.commit()
                    counts["error"] += 1
                    continue
                counts["ok" if written else "not_written"] += 1
            except crypto.KeyUnavailable:
                raise
            except Exception as e:  # noqa: BLE001 - один источник не отменяет остальные; значения в журнал не пишем
                db.rollback()
                log.error("Google: сбор %s упал (%s)", source, type(e).__name__)
                counts["error"] += 1
    if split.GOOGLE and "google_search" in todo and (known := state.get("token")):
        _split(factory, client_id, api, known, todo["google_search"], today, budget, counts)
    return counts


def _split(factory, client_id, api, token: str, subject: str, today: date, budget: Budget | None,
           counts: Counter) -> None:
    """Переходы по названию компании отдельно (search_split, Issue #2055): за то же окно и за закончившиеся месяцы.
    Дополнение к числам выше: сбой их не трогает и повторится в следующий прогон."""
    try:
        with factory() as db:
            due = split.months_due(db, client_id, "google", today)
        for span, (first, last) in [(split.LAST, _period("google_search", today)), *due]:
            if budget is not None and budget.expired():
                counts["split_timeout"] += 1
                return
            try:
                got = api.gsc_brand_split(token, subject, first.isoformat(), last.isoformat())
            except ga.ApiError as e:
                if e.status != 400:
                    counts["split_error"] += 1
                    return
                got = None  # разреза у этого сайта нет
                counts["split_declined"] += 1
            with factory() as db:
                if not guard(db, client_id, "google_search", subject):
                    return
                if got is None and split.known(db, client_id, "google", span, subject):
                    continue  # разовый отказ прежних чисел не стирает: устареют сами
                counts["split_" + split.put_google(db, client_id, span, subject, (first, last), got)] += 1
                db.commit()
    except Exception as e:  # noqa: BLE001 - дополнение не роняет сбор; значения в журнал не пишем
        log.error("Google: переходы по названию компании: ошибка %s", type(e).__name__)
        counts["split_failed"] += 1


def run(factory, gateway, api, deadline: float | None = None, hard_stop: float | None = None) -> Counter:
    """Один сбор по всем клиентам с подключением Google. Возвращает счетчики (без данных клиентов).

    deadline: момент time.monotonic(), после которого новых клиентов не начинаем (остальные в следующий прогон).
    hard_stop: момент time.monotonic(), позже которого клиент не начинает следующий источник; у каждого клиента свой
    предел CLIENT_LIMIT, ограниченный сверху hard_stop (Issue #523, collect_budget)."""
    counts = Counter()
    if not go.configured():
        counts["not_configured"] = 1  # выключатель: ключей приложения нет, токены не используются
        return counts
    deadline = deadline if deadline is not None else time.monotonic() + RUN_DEADLINE
    with run_lock(factory, LOCK_KEY) as got:
        if not got:
            return Counter(busy=1)
        with factory() as db:
            # давно не собиравшиеся первыми: по времени последней попытки сбора Google (site_metric.attempted_at),
            # клиенты без записей первыми; прогон, упершийся в срок, начнет следующий с остальных. Самая поздняя из
            # попыток: строка источника, который клиент убрал, больше не растет и держала бы его первым всегда
            last = (select(SiteMetric.client_id, func.max(SiteMetric.attempted_at).label("last"))
                    .where(SiteMetric.source.in_(sh.GOOGLE_KEYS)).group_by(SiteMetric.client_id).subquery())
            ids = list(db.scalars(
                select(Connection.client_id).outerjoin(last, last.c.client_id == Connection.client_id)
                .where(Connection.provider == conns.GOOGLE, Connection.status == "active")
                .order_by(last.c.last.asc().nulls_first(), Connection.created_at)))

        def collect(client_id) -> None:
            counts.update(collect_one(factory, client_id, gateway, api, budget=Budget(CLIENT_LIMIT, hard_stop)))

        each_client(ids, deadline, counts, collect, log, "Google: сбор клиента упал (%(error)s)", factory=factory)
    return counts


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    from echo_api.database import session_factory

    try:
        counts = run(session_factory(), go.GoogleGateway(), ga.GoogleApi())
    except Exception as e:  # noqa: BLE001 - база недоступна и т. п.
        log.error("Сбор чисел Google упал: %s", type(e).__name__)
        return 1
    print("итог Google: " + (", ".join("%s=%d" % kv for kv in sorted(counts.items())) or "подключений нет"))
    return 1 if counts["key_unavailable"] or counts["client_failed"] else 0


if __name__ == "__main__":
    sys.exit(main())
