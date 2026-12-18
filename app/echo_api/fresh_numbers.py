"""Оперативные числа: сегодня, вчера и последние 7 дней (решение 937, просьба владельца 18.12.2026).

Зачем: числа для анализа (периоды 28, 90 дней, «с начала», окно «Здоровья сайта») кончаются за несколько дней до
сегодня (metric_days.DAY_SOURCES, metrika_collect.PERIOD_GAP_DAYS: последние дни сервисы еще дорабатывают). Клиент,
который поставил счетчик сегодня, видел в Яндекс Метрике визиты, а в кабинете пустой экран. Теперь кабинет показывает
отдельно предварительные числа последних 7 дней с датой обновления, а числа для анализа остаются прежними.

Что собирается (источники OPERATIVE, только то, что сервис отдает за текущие дни):
- Яндекс Метрика (goals): визиты, визиты без роботов, заявки по отмеченным целям, по дням (те же запросы, что у
  metric_days._metrika_days);
- Search Console (google_search): показы, клики, CTR, позиция по дням вместе с неокончательными данными
  (dataState=all);
- GA4 (google_traffic): сеансы и пользователи по дням (GA4 отдает и сегодняшний день).
Вебмастер свежих чисел не отдает (история запросов приходит с задержкой в несколько дней): в ответе для него только
дата последнего дня с числами для анализа и причина webmaster_delay. Генеративный поиск Google оперативно не читается.

Хранение: site_metric_history с grain fresh (миграция 0088), по строке на день из последних FRESH_DAYS; при каждом
обновлении строки источника заменяются целиком (старые дни уходят), fetched_at = время обновления. Периоды для анализа
(grain day), окна и снимки эти строки не читают.

Когда обновляется (не усилитель запросов, AGENTS.md):
- сразу при первом подключении источника (first_collect, первым шагом задания, решение 840);
- раз в сутки по всем клиентам с активным подключением (token_health, после чисел дня и вклада статей, в остаток
  общего срока запуска METRICS_DEADLINE и HARD_STOP, решение 124; так же `echo-ctl token-health-run`);
- при открытии кабинета (GET /api/site/health/fresh), если числа старше STALE: в фоне, один поток на процесс, очередь
  не длиннее MAX_PENDING клиентов, попытка клиента не чаще RETRY (и удачная, и неудачная);
- режим «поддержка» обновления не ставит (только чтение), полная остановка обслуживания (service_hold) тоже.

Правила (AGENTS.md, «Честность»; решения 110, 805, 876):
- числа предварительные: в ответе preliminary и fetched_at, кабинет так их и подписывает;
- день без строки у сервиса это «сервис визитов или показов не прислал» (null), а не ноль; ноль только между днями
  с числами (zero_gaps, решение 805);
- сумма 7 дней считается по дням с числами и несет число таких дней (days_with_data): частичная сумма подписана, у
  пользователей GA4 суммы нет (не складываются);
- заявки только по нынешнему набору целей (site_health.history_values);
- числа Google поддержке не отдаются (hide_google); в журнал идут только коды и счетчики, без чисел и токенов.

Выключатель: ECHO_FRESH_NUMBERS=off (по умолчанию включено): обновления в фоне нет, ответ отдает то, что записано.
"""
import logging
import os
import sys
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from echo_api import connections as conns
from echo_api import crypto, lead_goals, service_hold
from echo_api import google_api as ga
from echo_api import metric_days as md
from echo_api import site_health as sh
from echo_api import yandex_api as ya
from echo_api import yandex_oauth as y
from echo_api.collect_budget import Budget, ClientTimeout
from echo_api.models import Site, SiteMetricHistory, now

log = logging.getLogger("echo_api.fresh_numbers")

GRAIN = "fresh"
FRESH_DAYS = 7  # сегодня и шесть дней до него
OPERATIVE = ("goals", "google_search", "google_traffic")  # источники, которые отдают числа текущих дней
SHOWN = ("goals", "search", "google_search", "google_traffic")  # порядок в ответе; search только с объяснением
STALE = timedelta(minutes=15)  # числа старше: при открытии кабинета обновляются в фоне
RETRY = timedelta(minutes=10)  # попытка клиента не чаще (и удачная, и неудачная): не усилитель запросов
JOB_LIMIT = 3 * 60  # секунд на обновление клиента целиком
MAX_PENDING = 50
ERROR_CODES = frozenset({"token_rejected", "rate_limited", "unavailable", "bad_response", "not_found", "forbidden",
                         "scope_missing", "quota_exceeded", "app_unavailable", "bad_id", "timeout", "not_active",
                         "error"})


def enabled() -> bool:
    return os.getenv("ECHO_FRESH_NUMBERS", "on").strip().lower() != "off"


def _today() -> date:
    return now().astimezone(sh.MSK).date()


def window(today: date) -> tuple[date, date]:
    return today - timedelta(days=FRESH_DAYS - 1), today


# ---------- запись ----------

def remember(db: Session, client_id, source: str, subject: str, days: dict, fetched_at: datetime,
             today: date | None = None) -> int:
    """Заменить оперативные числа источника клиента: {date: числа или None (сервис строки не прислал)}. Проверка
    каталогом site_health; один неверный день отклоняет всю пачку (MetricError). Дни вне окна FRESH_DAYS и позже
    сегодняшнего по Москве не принимаются. Прежние строки fresh этого источника (любого объекта) удаляются в той же
    транзакции. Сессию не фиксирует."""
    if source not in OPERATIVE:
        raise sh.MetricError("unknown_source")
    if not isinstance(subject, str) or not sh.norm_subject(subject) or len(subject) > 300:
        raise sh.MetricError("bad_subject")
    if not isinstance(fetched_at, datetime) or fetched_at.utcoffset() is None:
        raise sh.MetricError("bad_attempt")
    first, last = window(today or _today())
    rows = []
    for day, data in days.items():
        if not isinstance(day, date) or isinstance(day, datetime) or not first <= day <= last:
            raise sh.MetricError("bad_period")
        clean = {} if data is None else sh._clean(source, data)
        sh._check_consistency(source, clean)
        if all(v is None for v in clean.values()):
            clean = {}
        rows.append({"client_id": client_id, "source": source, "subject": sh.norm_subject(subject), "day": day,
                     "grain": GRAIN, "origin": "observed", "data": clean, "period_from": None, "period_to": None,
                     "fetched_at": fetched_at})
    db.execute(delete(SiteMetricHistory).where(SiteMetricHistory.client_id == client_id,
                                               SiteMetricHistory.source == source,
                                               SiteMetricHistory.grain == GRAIN))
    if rows:
        db.execute(insert(SiteMetricHistory).values(rows))
    return len(rows)


# ---------- обновление ----------

_lock = threading.Lock()
_pending: set = set()  # клиенты, которые ждут потока или обновляются сейчас
_attempted: dict = {}  # client_id -> время последней попытки (монотонные секунды)
_last: dict = {}  # (client_id, source) -> код исхода последней попытки (ok или код сбоя): объяснение в ответе


def _plan(db: Session, client_id) -> dict:
    """{источник: объект} оперативных источников: то же правило, что у чисел по дням (подключение активно, объект
    выбран, право выдано)."""
    return {k: v for k, v in md._plan(db, client_id).items() if k in OPERATIVE}


def collect_client(factory, client_id, yandex, google, budget: Budget, today: date | None = None) -> Counter:
    """Обновить оперативные числа одного клиента: каждый источник своим try. Возвращает счетчики исходов без данных
    клиента. yandex, google: пары (gateway, api) или None (сервис не настроен)."""
    counts = Counter()
    today = today or _today()
    if service_hold.held_in(factory, client_id, service_hold.FULL):
        counts["service_hold"] += 1
        return counts
    with factory() as db:
        todo = _plan(db, client_id)
        site = db.scalar(select(Site).where(Site.client_id == client_id))
        lead_ids = lead_goals.chosen(site) if site is not None else []
        db.rollback()
    first, last = window(today)
    tokens = {}
    yandex_stopped = False
    for source, subject in todo.items():
        is_google = source in md.GOOGLE_DAY
        if (is_google and google is None) or (not is_google and (yandex is None or yandex_stopped)):
            counts["skipped"] += 1
            continue
        if budget.expired():
            counts["client_timeout"] += 1
            break
        try:
            days = md._fetch(factory, client_id, source, subject, first, last, yandex, google, tokens, lead_ids,
                             budget, preliminary=True)
        except ClientTimeout:
            counts["client_timeout"] += 1
            _note(client_id, source, "timeout")
            break
        except (ya.ApiError, ga.ApiError) as e:
            code = e.code if e.code in ERROR_CODES else "error"
            counts["error_" + code] += 1
            _note(client_id, source, code)
            if not is_google and e.code in ("rate_limited", "token_rejected"):
                yandex_stopped = True  # общий для клиента отказ Яндекса: остальные вызовы клиента не делаем
            continue
        except crypto.KeyUnavailable:
            raise
        except (y.OAuthError, conns.TemporaryError, crypto.CryptoError) as e:
            counts["skipped_" + type(e).__name__] += 1
            _note(client_id, source, "not_active" if isinstance(e, y.OAuthError) else "error")
            continue
        except Exception as e:  # noqa: BLE001 - один источник не отменяет остальные; значения не пишем
            log.error("оперативные числа: источник %s упал (%s)", source, type(e).__name__)
            counts["error"] += 1
            _note(client_id, source, "error")
            continue
        with factory() as db:
            try:
                if not md._still_same(db, client_id, source, subject):
                    db.rollback()
                    counts["skipped"] += 1
                    continue
                remember(db, client_id, source, subject, days, now(), today)
                db.commit()
                counts["ok"] += 1
                _note(client_id, source, "ok")
            except sh.MetricError as e:
                db.rollback()
                counts["rejected"] += 1
                _note(client_id, source, "bad_response")
                log.warning("оперативные числа: источник %s отклонен (%s)", source, e)
    return counts


def _note(client_id, source: str, code: str) -> None:
    with _lock:
        _last[(client_id, source)] = code


def last_outcome(client_id, source: str) -> str | None:
    with _lock:
        return _last.get((client_id, source))


class Deps:
    """Сеть обновления: те же шлюзы и клиенты API, что у первого сбора. В тестах подменяется."""

    @staticmethod
    def factory():
        from echo_api.first_collect import Deps as FirstDeps

        return FirstDeps.factory()

    @staticmethod
    def yandex():
        from echo_api.first_collect import Deps as FirstDeps

        return FirstDeps.yandex()

    @staticmethod
    def google():
        from echo_api.first_collect import Deps as FirstDeps

        return FirstDeps.google()


class Runner:
    def __init__(self):
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="fresh-numbers")

    def submit(self, fn) -> None:
        self._pool.submit(fn)


_runner = Runner()
_deps = Deps()


def get_runner():
    return _runner


def get_deps():
    return _deps


def refreshing(client_id) -> bool:
    with _lock:
        return client_id in _pending


def schedule(client_id, runner=None, deps=None, clock=time.monotonic) -> bool:
    """Поставить обновление клиента в фоне. Ничего не ждет и не бросает. True: поставлено (или уже идет)."""
    if not enabled():
        return False
    moment = clock()
    with _lock:
        if client_id in _pending:
            return True
        tried = _attempted.get(client_id)
        if tried is not None and moment - tried < RETRY.total_seconds():
            return False
        if len(_pending) >= MAX_PENDING:
            log.warning("оперативные числа: очередь полна (%d), клиент %s не обновлен", MAX_PENDING, client_id)
            return False
        _pending.add(client_id)
        _attempted[client_id] = moment
    try:
        (runner or get_runner()).submit(lambda: _work(client_id, deps or get_deps()))
    except Exception as e:  # noqa: BLE001 - поток остановлен (выключение службы)
        with _lock:
            _pending.discard(client_id)
        log.warning("оперативные числа клиента %s не поставлены (%s)", client_id, type(e).__name__)
        return False
    return True


def _work(client_id, deps) -> None:
    try:
        counts = run_client(client_id, deps)
        log.info("оперативные числа клиента %s: %s", client_id,
                 ", ".join("%s=%d" % kv for kv in sorted(counts.items())) or "нечего собирать")
    except Exception as e:  # noqa: BLE001 - поток не должен умирать
        log.error("оперативные числа клиента %s упали (%s)", client_id, type(e).__name__)
    finally:
        with _lock:
            _pending.discard(client_id)


def run_client(client_id, deps, clock=time.monotonic, names=("yandex", "google")) -> Counter:
    """Обновление одного клиента со своими шлюзами (фон и первый сбор)."""
    factory = deps.factory()
    with factory() as db:
        todo = _plan(db, client_id)
        db.rollback()
    if not todo:
        return Counter(nothing_planned=1)
    wants_yandex = "yandex" in names and any(k not in md.GOOGLE_DAY for k in todo)
    wants_google = "google" in names and any(k in md.GOOGLE_DAY for k in todo)
    yandex = deps.yandex() if wants_yandex else None
    google = deps.google() if wants_google else None
    try:
        return collect_client(factory, client_id, yandex, google, Budget(JOB_LIMIT, clock() + JOB_LIMIT, clock=clock))
    except crypto.KeyUnavailable:
        log.error("оперативные числа: ключ шифрования токенов недоступен (TOKEN_ENC_KEY)")
        return Counter(key_unavailable=1)
    finally:
        if yandex is not None:
            getattr(yandex[1], "forget_tokens", lambda: None)()


def collect_safely(factory, client_id, yandex, google, budget: Budget) -> Counter:
    """Для первого сбора: тот же сбор в его задании, любой сбой только счетчиком (задание продолжается)."""
    with _lock:
        _attempted[client_id] = time.monotonic()
    try:
        return Counter({"fresh_" + k: v for k, v in collect_client(factory, client_id, yandex, google,
                                                                     budget).items()})
    except crypto.KeyUnavailable:
        raise
    except Exception as e:  # noqa: BLE001
        log.error("первый сбор клиента %s, оперативные числа: ошибка %s", client_id, type(e).__name__)
        return Counter(fresh_error=1)


RUN_DEADLINE = 5 * 60  # секунд на суточный прогон по клиентам


def run(factory, yandex=None, google=None, deadline: float | None = None, hard_stop: float | None = None) -> Counter:
    """Суточный прогон (token_health, после чисел дня и вклада статей): оперативные числа всех клиентов с активным
    подключением, чтобы «вчера» и «7 дней» были утром и у тех, кто кабинет не открывал, и чтобы проверка на сервере
    (`echo-ctl token-health-run`) могла их обновить. Сбой клиента не останавливает остальных; недоступный ключ
    останавливает. deadline: после этого момента (time.monotonic) новых клиентов не берем, но не позже RUN_DEADLINE от
    начала; hard_stop: общий жесткий срок запуска, позже которого предел клиента не кончается (решение 124)."""
    counts = Counter()
    if not enabled():
        counts["disabled"] = 1
        return counts
    from echo_api import google_oauth as go

    if google is not None and not go.configured():
        google = None
    ids = md.due_clients(factory)
    stop_at = time.monotonic() + RUN_DEADLINE
    if deadline is not None:
        stop_at = min(stop_at, deadline)
    for n, client_id in enumerate(ids):
        if time.monotonic() >= stop_at:
            counts["not_collected"] = len(ids) - n
            break
        try:
            with _lock:
                _attempted[client_id] = time.monotonic()
            counts.update(collect_client(factory, client_id, yandex, google, Budget(JOB_LIMIT, hard_stop)))
        except crypto.KeyUnavailable:
            counts["key_unavailable"] += 1
            log.error("ключ шифрования токенов недоступен: оперативные числа не читались")
            break
        except Exception as e:  # noqa: BLE001 - один клиент не останавливает остальных
            counts["client_failed"] += 1
            log.error("оперативные числа: клиент %s (%s)", client_id, type(e).__name__)
        finally:
            if yandex is not None:
                getattr(yandex[1], "forget_tokens", lambda: None)()
    return counts


def failed(counts: Counter) -> bool:
    """Сбой, о котором нужно знать: ключ шифрования или наша ошибка. Отказ сервиса повторится при открытии кабинета."""
    return bool(counts["key_unavailable"] or counts["client_failed"] or counts["error"])


# ---------- ответ кабинету ----------

def _rows(db: Session, client_id, source: str, subject: str, first: date, last: date) -> dict:
    rows = db.scalars(select(SiteMetricHistory).where(
        SiteMetricHistory.client_id == client_id, SiteMetricHistory.source == source,
        SiteMetricHistory.subject == subject, SiteMetricHistory.grain == GRAIN,
        SiteMetricHistory.day >= first, SiteMetricHistory.day <= last))
    return {r.day: r for r in rows}


def _latest_settled(db: Session, client_id, source: str, subject: str) -> date | None:
    """Последний день с числами среди чисел для анализа (grain day): до какой даты дошел анализ."""
    rows = db.scalars(select(SiteMetricHistory).where(
        SiteMetricHistory.client_id == client_id, SiteMetricHistory.source == source,
        SiteMetricHistory.subject == subject, SiteMetricHistory.grain == md.GRAIN)
        .order_by(SiteMetricHistory.day.desc()).limit(md.REFRESH_DAYS + 1))
    for r in rows:
        if isinstance(r.data, dict) and any(v is not None for v in r.data.values()):
            return r.day
    return None


def week_values(source: str, points: list) -> dict:
    """Сумма дней с числами из points (day_points): {"values", "days_with_data", "days", "from_day"}. Сумма только по
    складываемым числам; у позиции взвешенное по показам среднее, у CTR доля из сумм; пользователей GA4 нет."""
    keys = [m[0] for m in sh.public_metrics(source)]
    filled = [p for p in points if p["state"] == "ok"]
    out = {k: None for k in keys}
    if filled:
        for key in md.ADDITIVE[source]:
            if key in keys:
                vals = [p["values"].get(key) for p in filled]
                if all(v is not None for v in vals):
                    out[key] = sum(vals)
        shows = out.get("impressions")
        if "ctr" in keys:
            clicks = out.get("clicks")
            out["ctr"] = round(clicks * 100 / shows, 2) if shows and clicks is not None else None
        if "avg_position" in keys and shows:
            weighted = [(p["values"]["impressions"], p["values"].get("avg_position")) for p in filled
                        if (p["values"].get("impressions") or 0) > 0]
            if all(pos is not None for _, pos in weighted):
                avg = sum(w * pos for w, pos in weighted) / shows
                out["avg_position"] = round(avg, 2) if avg >= 1 else None
    return {"values": out, "days": len(points), "days_with_data": len(filled),
            "from_day": filled[0]["day"] if filled else None}


def _source_view(db: Session, client_id, key: str, site, conn, gconn, today: date) -> dict:
    spec = sh.SOURCES[key]
    lag = md.DAY_SOURCES[key]
    body = {"source": key, "title": spec["title"], "origin": spec["origin"], "status": "no_data", "reason": None,
            "preliminary": True, "fetched_at": None, "lag_days": lag,
            "settled_through": (today - timedelta(days=lag)).isoformat(), "latest_settled_day": None,
            "metrics": [{"key": m[0], "label": m[1], "unit": m[2]} for m in sh.public_metrics(key)],
            "today": None, "yesterday": None, "week": None, "days": [], "last_error": None}
    closed = sh.gate(key, site, conn, gconn)
    if closed is not None:
        body.update(status=closed["status"], reason=closed["reason"])
        return body
    subject = sh.subject_of(key, site)
    latest = _latest_settled(db, client_id, key, subject)
    body["latest_settled_day"] = latest.isoformat() if latest else None
    yandex = spec["needs"] in ("webmaster", "metrika")
    if yandex and conn is not None and conn.status == "needs_action":
        body.update(status="action_required", reason=conn.reason or "unknown")
        return body
    if key not in OPERATIVE:
        body.update(status="not_supported", reason="webmaster_delay")  # Вебмастер свежих чисел не отдает
        return body
    first, last = window(today)
    rows = _rows(db, client_id, key, subject, first, last)
    outcome = last_outcome(client_id, key)
    if outcome not in (None, "ok"):
        body["last_error"] = outcome
    if not rows:
        if refreshing(client_id):
            body.update(status="pending", reason="fresh_loading")
        elif outcome not in (None, "ok"):
            body.update(status="error", reason=outcome)
        else:
            body["reason"] = "fresh_not_loaded"
        return body
    points = md.day_points(key, rows, first, last, site)
    body["fetched_at"] = sh._iso(max(r.fetched_at for r in rows.values()))
    body["days"] = points
    by_day = {p["day"]: p for p in points}
    body["today"] = by_day.get(today.isoformat())
    body["yesterday"] = by_day.get((today - timedelta(days=1)).isoformat())
    body["week"] = week_values(key, points)
    if body["week"]["days_with_data"] == 0:
        body["reason"] = NO_ROWS.get(key, "fresh_no_rows")  # сервис за 7 дней строк не прислал: не ноль
        return body
    body["status"] = "ok"
    return body


NO_ROWS = {"goals": "fresh_no_visits", "google_search": "fresh_no_rows", "google_traffic": "fresh_no_rows"}


def oldest_fetch(db: Session, client_id, sources=OPERATIVE) -> datetime | None:
    """Самое старое время обновления среди записанных оперативных чисел клиента по этим источникам (None: их нет).
    Строки источника, ушедшего из плана (сняли счетчик, сменили ресурс), обновление не торопят."""
    rows = db.scalars(select(SiteMetricHistory.fetched_at).where(
        SiteMetricHistory.client_id == client_id, SiteMetricHistory.grain == GRAIN,
        SiteMetricHistory.source.in_(tuple(sources))))
    return min(rows, default=None)


def view(db: Session, client_id, today: date | None = None) -> dict:
    """Ответ GET /api/site/health/fresh. Только чтение. Каждый источник отдельно: сбой одного не роняет ответ."""
    today = today or _today()
    site = db.scalar(select(Site).where(Site.client_id == client_id))
    conn = conns.get(db, client_id)
    gconn = conns.get(db, client_id, provider=conns.GOOGLE)
    sources = []
    for key in SHOWN:
        try:
            sources.append(_source_view(db, client_id, key, site, conn, gconn, today))
        except Exception:  # noqa: BLE001 - один источник не должен ронять ответ; значения не пишем
            log.warning("оперативные числа: источник %s не собран (%s)", key, type(sys.exc_info()[1]).__name__)
            db.rollback()
            spec = sh.SOURCES[key]
            sources.append({"source": key, "title": spec["title"], "origin": spec["origin"], "status": "error",
                            "reason": "internal", "preliminary": True, "fetched_at": None,
                            "lag_days": md.DAY_SOURCES[key], "settled_through": None, "latest_settled_day": None,
                            "metrics": [], "today": None, "yesterday": None, "week": None, "days": [],
                            "last_error": None})
    return {"today": today.isoformat(), "generated_at": sh._iso(now()), "refreshing": refreshing(client_id),
            "sources": sources}


def needs_refresh(db: Session, client_id, moment: datetime | None = None) -> bool:
    """Есть что обновлять, и записанное старше STALE, его нет или у источника из плана чисел еще нет (подключили
    GA4 или Search Console). Только чтение."""
    planned = set(_plan(db, client_id))
    if not planned:
        return False
    oldest = oldest_fetch(db, client_id, planned)
    if oldest is None:
        return True
    have = set(db.scalars(select(SiteMetricHistory.source).where(
        SiteMetricHistory.client_id == client_id, SiteMetricHistory.grain == GRAIN).distinct()))
    if planned - have:
        return True
    return (moment or now()) - sh._aware(oldest) >= STALE


def hide_google(body: dict) -> dict:
    """Режим «поддержка»: числа Google скрыты (решение 110), остаются статус и причина."""
    out = []
    for s in body.get("sources", []):
        if s.get("source") in sh.GOOGLE_KEYS:
            hidden = s.get("status") == "ok" or s.get("reason") in ("fresh_no_rows",)
            s = dict(s, today=None, yesterday=None, week=None, days=[], fetched_at=None, latest_settled_day=None,
                     last_error=None)
            if hidden:
                s.update(status="no_data", reason="support_hidden")
        out.append(s)
    return dict(body, sources=out)
