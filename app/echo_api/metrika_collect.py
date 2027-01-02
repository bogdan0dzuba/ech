"""Ежедневный сбор Яндекс Метрики клиентов (Issue #35): `python -m echo_api.metrika_collect`.

Чтение (право metrika:read; счетчик создает site_setup, решения 1247 и 1284). Пишет одно: недостающие цели-заявки, если
клиент разрешил (counter_goals, Issue #2233).
Для каждого клиента с активным подключением Яндекса и выбранным счетчиком:
1. токен берется только из подключения этого клиента (connections.access, обновление под блокировкой строки);
2. читается счетчик (проверка доступа) и итоги за окно PERIOD_DAYS суток, закончившееся PERIOD_GAP_DAYS суток назад
   (docs/SEO-INTEGRATIONS.md, раздел 7): все визиты и визиты без роботов (фильтр `ym:s:isRobot=='No'`, Issue #606)
   и заявки, то есть достижения только целей-заявок (Issue #603, echo_api.lead_goals);
   цели читаются, когда что-то отмечено (проверить, что отмеченные цели еще есть в счетчике) и когда человек целей не
   выбирал: тогда сервер сам берет однозначные (_auto_goals, Issue #2005), а если их нет и клиент разрешил, создает
   (counter_goals, Issue #2233);
3. числа пишутся в site_metric источником «goals» через site_health.record, сбой через record_error;
4. после удачной записи итогов тем же токеном собираются визиты и заявки по источнику визита по дням
   (echo_api.traffic_sources, Issue #613); их сбой пишется отдельно и итоги не меняет, наша ошибка в них дает исход
   sources_error;
5. тем же токеном собираются страницы сайта за периоды 28, 90 дней и «с начала работы» (echo_api.site_pages,
   решение 872) и по дням (echo_api.site_page_days, Issue #760): сбой периода пишется в site_page_window, итоги и
   разрезы не меняет, наша ошибка дает исход pages_error, иной сбой виден счетчиком pages_<код>.

Правила (решения 6, 78 и 115; Issue #35, комментарий 14.12.2026, где требования решения 78 названы решением 83 по
номеру до слияния PR 308; AGENTS.md «Честность»):
- два прогона одного клиента и источника не идут одновременно: advisory-блокировка PostgreSQL на пару клиент плюс
  источник (source_lock); сбор другого клиента ее не касается;
- начало прогона (attempted_at) берется после захвата блокировки и передается в record и record_error; после записи
  сессия фиксируется (record, record_error) и закрывается, между запросами к Яндексу транзакция не держится;
- период обязателен с обоими краями: PERIOD_DAYS суток по московскому времени, последние из них за PERIOD_GAP_DAYS
  суток до сегодняшнего дня (последние дни неполные, отступ как в движке); даты Метрика считает по часовому поясу
  счетчика (не проверено), отступ в трое суток делает разницу поясов и час запуска несущественными;
- нет данных = None, не ноль: цели заявок не выбраны, отмеченной цели больше нет в счетчике, Метрика не дала число:
  leads = None (сумма всех целей больше не считается: это были не заявки); Метрика не приняла фильтр роботов:
  visits_no_robots = None, остальные числа пишутся (фильтр названия измерения по справочнику, на живом счетчике не
  проверен); выборка (sampled) в основном отчете или непонятный ответ: запись числами не делается, статус error с
  прежними числами и датой;
- окно без единого визита у счетчика, у которого чисел еще не было (итог визитов 0), не пишется нулем: отметка
  проверки no_rows, на экране «Метрика пока не зафиксировала визитов» с датой проверки, в «Аналитике» та же причина;
  у счетчика с прежними числами такое окно это измеренный ноль (снятый счетчик) и пишется нулем (решение 876);
- число заявок несет отпечаток набора целей (leads_set): после смены выбора кабинет не показывает число прежнего набора;
- сбой клиента (Яндекс недоступен, 429, токен отвергнут, наша ошибка) не останавливает остальных клиентов; 429 и
  Retry-After: внутри клиента не ждем, причина rate_limited; в суточном запуске на паузе стоит весь его аккаунт
  Яндекса, а клиент берется еще раз после нее (account_limit, Issue #1777); отказ API Метрики (401, 403) статус
  подключения не меняет (это делает token_health), а обновление просроченного токена через connections.access меняет
  его, как везде: invalid_grant или нет refresh-токена это needs_action, урезанные права это needs_action с причиной
  scopes_missing; после этого прогон такого клиента пропускается (needs_action) или идет со свежим токеном;
- токены, тела ответов Яндекса и адреса сайтов в журнал не пишутся: только id клиента и код исхода.

Раз в сутки запускается из `token_health.main` (тот же таймер echo-token-health, решение 118, unit-файлы не менялись);
собственного таймера нет.
"""
import hashlib
import logging
import sys
import time
from collections import Counter
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from datetime import time as dtime

from sqlalchemy import and_, func, select, text
from sqlalchemy.orm import Session

from echo_api import connections as conns
from echo_api import counter_goals, crypto, lead_goals, service_hold
from echo_api import site_health as sh
from echo_api import site_pages as sp
from echo_api import traffic_sources as ts
from echo_api import yandex_oauth as y
from echo_api.collect_budget import CLIENT_LIMIT, Budget, ClientTimeout
from echo_api.collect_run import each_client
from echo_api.models import Connection, Site, SiteMetric, SiteMetricHistory, now
from echo_api.yandex_api import METRIKA_NO_ROBOTS, ApiError

log = logging.getLogger("echo_api.metrika_collect")

SOURCE = "goals"  # ключ источника в site_metric и ck_site_metric_source (миграция 0022): новой миграции не нужно
PERIOD_DAYS = 28  # длина окна чисел в сутках (SEO-INTEGRATIONS, раздел 7)
PERIOD_GAP_DAYS = 3  # сколько суток до сегодняшнего не берем: последний день окна это сегодня минус 3; данные неполные
RUN_DEADLINE = 20 * 60  # секунд на прогон; остальные клиенты первыми в следующем
LOCK_NS = 35_001  # первый ключ advisory-блокировки (пространство «сборщик Метрики»); второй: клиент и источник
MSK = timezone(timedelta(hours=3))  # Москва без перехода на летнее время

# код ошибки Яндекс-клиента -> код сбоя сбора из закрытого списка site_health.ERROR_CODES
ERROR_MAP = {
    "token_rejected": "token_rejected", "not_found": "not_found",
    "rate_limited": "rate_limited", "unavailable": "yandex_unavailable", "bad_response": "bad_response",
}


@contextmanager
def source_lock(engine, client_id, source):
    """Блокировка PostgreSQL на пару клиент плюс источник (решения 78 и 115): истина, если захвачена. Сессионная, на
    своем соединении, не держит транзакцию; снимается при выходе и при обрыве соединения. Не захвачена: идет другой
    прогон этого клиента и источника, этот пропускается."""
    digest = hashlib.sha256(("%s:%s" % (client_id, source)).encode()).digest()
    keys = {"a": LOCK_NS, "b": int.from_bytes(digest[:4], "big", signed=True)}
    with engine.connect() as lock:
        got = bool(lock.scalar(text("SELECT pg_try_advisory_lock(:a, :b)"), keys))
        lock.commit()
        try:
            yield got
        finally:
            if got:
                try:
                    released = lock.scalar(text("SELECT pg_advisory_unlock(:a, :b)"), keys)
                    lock.commit()
                    if released is not True:  # блокировки здесь не было: соединение закрываем
                        log.warning("блокировка клиента %s не была удержана до конца прогона", client_id)
                        lock.invalidate()
                except Exception as e:  # noqa: BLE001 - исключение тела не затираем
                    log.warning("блокировка клиента %s не снята явно (%s)", client_id, type(e).__name__)
                    try:
                        lock.invalidate()  # соединение закрывается, сервер снимает блокировку, в пул она не вернется
                    except Exception:  # noqa: BLE001 - закрыть не удалось: больше сделать нечего
                        pass


def period(moment: datetime | None = None) -> tuple[datetime, datetime]:
    """(начало, конец) окна чисел: PERIOD_DAYS суток по Москве, последние из них за PERIOD_GAP_DAYS суток до сегодня."""
    today = (moment or now()).astimezone(MSK).date()
    last = today - timedelta(days=PERIOD_GAP_DAYS)
    first = last - timedelta(days=PERIOD_DAYS - 1)
    return (datetime.combine(first, dtime.min, MSK), datetime.combine(last, dtime(23, 59, 59), MSK))


def fetch(api, token: str, counter: int, first: datetime, last: datetime, lead_ids=(),
          budget: Budget | None = None, goals: list | None = None) -> dict:
    """Числа счетчика за период: {"visits", "visits_no_robots", "leads", "leads_set"}; None = Метрика не дала число,
    его нельзя считать полным или так посчитать нельзя. Любой сбой Яндекса поднимается как ApiError (код как у
    YandexApi). lead_ids: цели-заявки клиента (lead_goals.chosen): пусто = заявок нет (None) и список целей не читается;
    цель, которой больше нет в счетчике, дает leads = None (неполную сумму не показываем). budget: перед каждым запросом
    проверяется время клиента (ClientTimeout, Issue #523): не больше четырех запросов. goals: список целей счетчика,
    если его в этом прогоне уже прочли (_auto_goals)."""
    check = budget.check if budget is not None else (lambda: None)
    ids = lead_goals.normalize(list(lead_ids)) or []
    check()
    api.metrika_counter(token, counter)  # доступ к счетчику (not_found, token_rejected раньше, чем отчеты)
    count_goals = False
    if ids:
        if goals is None:
            check()
            goals = api.metrika_goals(token, counter)
        present = {g["id"] for g in goals}
        count_goals = all(i in present for i in ids)
        if not count_goals:
            log.info("метрика: отмеченных целей-заявок в счетчике больше нет (%d из %d)", len(ids) - len(
                [i for i in ids if i in present]), len(ids))
    metrics = ["ym:s:visits"] + (["ym:s:goal%dreaches" % i for i in ids] if count_goals else [])
    check()
    got = api.metrika_totals(token, counter, metrics, first.date(), last.date())  # до 20 показателей: один запрос
    if got["sampled"]:
        raise ApiError("bad_response")  # числа по выборке не выдаем за точные
    values = got["values"]
    reaches = values[1:]
    leads = None if not count_goals or any(v is None for v in reaches) else sum(reaches)
    # визиты без роботов: отдельный запрос с фильтром. Метрика не приняла фильтр (bad_response) или ответила выборкой:
    # этого числа нет, остальные числа это не отменяет. Сбои доступа, лимит и недоступность поднимаются как всегда
    check()
    robots_free = None
    try:
        filtered = api.metrika_totals(token, counter, ["ym:s:visits"], first.date(), last.date(),
                                      filters=METRIKA_NO_ROBOTS)
        if not filtered["sampled"]:
            robots_free = filtered["values"][0]
    except ApiError as e:
        if e.code != "bad_response":
            raise
    if robots_free is not None:
        try:
            # границы каталога: иначе record отказал бы всему прогону из-за одного числа
            robots_free = sh._number(robots_free, True, 0, 10**12)
        except sh.MetricError:
            robots_free = None
    if robots_free is not None and values[0] is not None and robots_free > values[0]:
        robots_free = None  # без роботов больше, чем всех: ответ противоречив, этого числа не показываем
        log.info("метрика: визитов без роботов больше всех визитов, число отброшено")
    if robots_free is None:
        log.info("метрика: визитов без роботов нет (фильтр не принят или Метрика не дала число)")
    return {"visits": values[0], "visits_no_robots": robots_free, "leads": leads,
            "leads_set": lead_goals.fingerprint(ids) if leads is not None else None}


def _create_goals(factory, api, token: str, client_id, counter: int, goals: list, budget: Budget | None,
                  notes: Counter | None) -> list:
    """Считать заявки не по чему: создать цели в счетчике, если клиент это разрешил (Issue #2233, counter_goals). Список
    целей после этого; сбой оставляет прежний, сбор чисел идет дальше."""
    try:
        done = counter_goals.ensure(factory, client_id, api, token, counter, goals, budget)
        for word in done:
            log.info("метрика клиента %s: цели-заявки: %s", client_id, word)
            if notes is not None and word not in counter_goals.USUAL:
                notes["goals_" + word] += 1
        return api.metrika_goals(token, counter) if "created" in done else goals
    except ApiError as e:
        if e.code == "rate_limited":
            raise
        log.info("метрика клиента %s: цели-заявки не созданы (%s)", client_id, e.code)
        return goals


def _auto_goals(factory, db: Session, api, token: str, client_id, counter: int, budget: Budget | None = None,
                notes: Counter | None = None) -> tuple[list[int], list | None]:
    """Человек целей не выбирал: взять однозначные цели счетчика (Issue #2005), а если их нет, создать. Возвращает
    (цели-заявки этого прогона, прочитанный список целей). Список не прочитан: в этом прогоне заявок нет, визиты
    собираются, взятый раньше набор остается до следующего сбора; исключение rate_limited, при нем аккаунт ждет, как
    при любом запросе. Запись под блокировкой строки сайта, как в lead_goals_routes.choose: человек или смена счетчика
    успели раньше, значит действует их выбор."""
    if budget is not None:
        budget.check()
    try:
        goals = api.metrika_goals(token, counter)
    except ApiError as e:
        if e.code == "rate_limited":
            raise
        log.info("метрика клиента %s: список целей не прочитан (%s)", client_id, e.code)
        return [], None
    goals = _create_goals(factory, api, token, client_id, counter, goals, budget, notes)
    try:
        site = db.scalar(select(Site).where(Site.client_id == client_id).with_for_update()
                         .execution_options(populate_existing=True))
        if site is None or site.metrika_counter_id != counter:
            return [], goals
        if lead_goals.open_to_auto(site) and lead_goals.refresh_auto(site, goals):
            log.info("метрика клиента %s: сервер пересмотрел цели-заявки, взято %d", client_id,
                     len(lead_goals.chosen(site)))
        ids = lead_goals.chosen(site)
        db.commit()
        return ids, goals
    finally:
        db.rollback()  # на время запросов к Яндексу транзакции нет


def _ever_counted(db: Session, client_id, subject: str) -> bool:
    """Насчитывал ли этот счетчик хоть один визит: в нынешней строке goals того же счетчика или в любой точке его
    истории (окно или день) визитов больше 0 (решение 876). Нет: окно без визитов это «визитов не зафиксировано», а не
    ноль (прежний код писал такой 0 числом, он визитом не считается). Сессию не фиксирует, транзакцию закрывает."""
    try:
        row = db.get(SiteMetric, (client_id, SOURCE))
        if row is not None and row.subject == subject and isinstance(row.data, dict) \
                and isinstance(row.data.get("visits"), int | float) and row.data["visits"] > 0:
            return True
        visits = SiteMetricHistory.data["visits"]
        return db.scalar(select(SiteMetricHistory.day).where(
            SiteMetricHistory.client_id == client_id, SiteMetricHistory.source == SOURCE,
            SiteMetricHistory.subject == subject, func.jsonb_typeof(visits) == "number",
            # оперативные числа (grain fresh, решение 937) не в счет: визиты сегодняшнего дня не делают пустое окно
            # анализа измеренным нулем у счетчика, поставленного сегодня
            SiteMetricHistory.grain.in_(("window", "day")),
            visits.as_float() > 0).limit(1)) is not None
    finally:
        db.rollback()


def _fail(db: Session, client_id, subject: str, code: str, started: datetime) -> None:
    """Записать сбой сбора (прежние числа остаются). Сама запись не должна ронять прогон."""
    try:
        sh.record_error(db, client_id, SOURCE, subject, code, started_at=started)
        db.commit()
    except Exception as e:  # noqa: BLE001 - запись сбоя не должна ронять сбор остальных клиентов
        db.rollback()
        log.error("метрика клиента %s: сбой не записан (%s)", client_id, type(e).__name__)
    else:
        db.rollback()  # отброшенная запись оставляет сессию в транзакции


def _collect_locked(factory, gateway, api, client_id, budget: Budget | None = None,
                    notes: Counter | None = None) -> str:
    started = now()  # начало прогона: после захвата блокировки, поэтому не раньше конца предыдущего
    with factory() as db:
        site = db.scalar(select(Site).where(Site.client_id == client_id))
        conn = conns.get(db, client_id)
        if site is None or not site.metrika_counter_id:
            db.rollback()
            return "no_counter"
        if conn is None or conn.status == "revoked":
            db.rollback()
            return "not_connected"
        if conn.status != "active":
            db.rollback()
            return "needs_action"  # кабинет показывает «нужно действие»; к Яндексу не ходим (как token_health)
        counter, subject = site.metrika_counter_id, sh.subject_of(SOURCE, site)
        picked = lead_goals.chosen(site)  # цели-заявки клиента на этот прогон; смена выбора учтется следующим
        by_server, goals = lead_goals.open_to_auto(site), None
        try:
            try:
                token, _ = conns.access(db, conn, gateway)
            finally:
                db.rollback()  # на время запросов к Яндексу транзакции нет
            first, last = period(started)
            try:
                if by_server:
                    picked, goals = _auto_goals(factory, db, api, token, client_id, counter, budget, notes)
                numbers = fetch(api, token, counter, first, last, picked, budget, goals)
                if numbers["leads"] == 0 and first.date() < counter_goals.counts_from(db, client_id, subject, picked):
                    # цель создали мы внутри этого окна: до первой заявки или полного окна это «нет данных», не ноль
                    numbers.update(leads=None, leads_set=None)
                db.rollback()
            except ApiError as e:
                _fail(db, client_id, subject, ERROR_MAP.get(e.code, "error"), started)
                log.info("метрика клиента %s: сбой %s%s", client_id, e.code,
                         "" if e.retry_after is None else ", повтор через %d с" % e.retry_after)
                return "rate_limited" if e.code == "rate_limited" else e.code
            done = "ok"
            if numbers["visits"] == 0 and (numbers["leads"] or numbers["visits_no_robots"]):
                _fail(db, client_id, subject, "bad_response", started)  # заявки или люди без визитов: противоречие
                return "bad_numbers"
            if numbers["visits"] == 0 and not _ever_counted(db, client_id, subject):
                # у этого счетчика еще не было ни одного визита (итог 0, строк отчета нет): это «визитов не
                # зафиксировано», а не ноль трафика сайта (счетчик создан недавно или его кода нет на сайте; решение
                # 876). Как у Google без строк: отметка проверки no_rows без чисел. Если числа у счетчика уже были,
                # окно без визитов это измеренный ноль (снятый счетчик, решение 149 no_visits_in_window): он пишется
                # нулем ниже, прежние визиты за нынешние не выдаются. Разрез по источникам читается в обоих случаях
                # (решение 149): он сам различает «визитов еще не было» и «за окно визитов нет»
                _fail(db, client_id, subject, "no_rows", started)
                done = "no_visits"
            else:
                try:
                    wrote = sh.record(db, client_id, SOURCE, subject, numbers, period_from=first, period_to=last,
                                      fetched_at=now(), attempted_at=started)
                except sh.MetricError as e:  # числа не прошли проверку (вне границ, нет ни одного)
                    db.rollback()
                    _fail(db, client_id, subject, "bad_response", started)
                    log.info("метрика клиента %s: числа не приняты (%s)", client_id, e)
                    return "bad_numbers"
                db.rollback()
                if not wrote:
                    return "superseded"
            # разрезы по источнику визита (Issue #613): тот же токен, блокировка и предел времени; заявки только по
            # целям, по которым итог уже посчитан (все отмеченные есть в счетчике). Сбой разрезов итоги не меняет
            leads_ids = picked if numbers["leads"] is not None else ()
            sliced, why, rest, big = ts.refresh(db, api, token, client_id, counter, last.date(), leads_ids, started,
                                                budget)
            # страницы сайта (решение 872): тот же токен, блокировка и предел времени; сбой итоги и разрезы не меняет,
            # и разрезы его не отменяют (у них отдельная запись сбоя)
            paged = sp.refresh(db, api, token, client_id, counter, last.date(), leads_ids, started, budget)
            if notes is not None and paged != "ok" and (paged != "error" or sliced != "ok"):
                # иной сбой страниц это пометка; наша ошибка при удачных разрезах это исход клиента pages_error ниже
                notes["pages_" + (paged if paged in sh.ERROR_CODES else "error")] += 1
            if sliced == "ok":
                if notes is not None:
                    for source in rest:  # источники, где визиты «без страницы» взяты остатком основы (Issue #759)
                        notes["rest_" + source] += 1
                    for source in big:  # остаток не меньше половины визитов источника за окно
                        notes["rest_big_" + source] += 1
                return "pages_error" if paged == "error" else done
            # наша ошибка поднимает код выхода; остальные сбои разреза (Яндекс, отчет нельзя принять, предел времени)
            # сбор не роняют, но в счетчиках видны с причиной (Issue #759: закрытый код, без значений)
            return "sources_error" if sliced == "error" else "sources_" + (why or sliced)
        except crypto.KeyUnavailable:
            db.rollback()
            raise
        except ClientTimeout:  # время клиента вышло между запросами: прежние числа остаются, источник говорит «timeout»
            db.rollback()
            _fail(db, client_id, subject, "timeout", started)
            log.warning("метрика клиента %s: не уложился в предел времени", client_id)
            return "client_timeout"
        except crypto.CryptoError:
            _fail(db, client_id, subject, "error", started)
            return "unreadable"
        except conns.TemporaryError:
            _fail(db, client_id, subject, "yandex_unavailable", started)
            return "unavailable"
        except y.OAuthError:  # отказ по существу (статус уже выставлен) или «Отключить» посреди прогона
            db.rollback()
            state = db.scalar(select(Connection.status).where(Connection.id == conn.id))
            return "not_connected" if state == "revoked" else "needs_action"
        except Exception as e:  # noqa: BLE001 - наша ошибка: клиент помечается сбоем, остальные собираются
            db.rollback()
            log.error("метрика клиента %s: ошибка %s", client_id, type(e).__name__)
            _fail(db, client_id, subject, "error", started)
            return "error"


def collect_client(factory, gateway, api, client_id, budget: Budget | None = None,
                   notes: Counter | None = None) -> str:
    """Один клиент, один прогон под блокировкой. Исход: ok, superseded (в базе уже прогон новее), busy (идет другой
    прогон), no_visits (за окно ни одного визита: отметка no_rows, решение 876), no_counter, not_connected,
    needs_action, unavailable, unreadable, bad_numbers, error или код ошибки Яндекса (rate_limited, token_rejected,
    not_found, bad_response, а также bad_counter, bad_metric, bad_period, bad_filter: это наша ошибка, в базе
    пишется как error) или client_timeout (не уложился в предел времени, в базе timeout), или sources_error (итоги
    записаны, а разрезы по источнику визита упали нашей ошибкой, Issue #613), или sources_<код> (итоги записаны,
    разрез не собран по иной причине: подробность из traffic_sources.DETAILS или код сбоя, например
    sources_totals_less; Issue #759, подробность и в `echo-ctl numbers`), или pages_error (итоги и разрезы записаны,
    а страницы сайта упали нашей ошибкой, решение 872; иной сбой страниц это пометка pages_<код>).
    notes: счетчик, в который сбор добавляет служебные пометки (rest_<источник>: у клиента визиты без ссылающейся
    страницы взяты остатком основы этого источника), не исходы клиента.
    service_hold: полная остановка клиента (заявка одобрена или просрочена, закрыт, удален): сбора нет."""
    if service_hold.held_in(factory, client_id, service_hold.FULL):
        return "service_hold"
    with source_lock(factory.kw["bind"], client_id, SOURCE) as got:
        if not got:
            return "busy"
        return _collect_locked(factory, gateway, api, client_id, budget, notes)


def due_clients(factory) -> list:
    """Клиенты с активным подключением и выбранным счетчиком; давно не собиравшиеся первыми."""
    with factory() as db:
        query = (
            select(Site.client_id)
            .join(Connection, and_(Connection.client_id == Site.client_id, Connection.provider == conns.PROVIDER))
            .outerjoin(SiteMetric, and_(SiteMetric.client_id == Site.client_id, SiteMetric.source == SOURCE))
            .where(Connection.status == "active", Site.metrika_counter_id.is_not(None))
            .order_by(SiteMetric.attempted_at.asc().nulls_first(), Site.client_id)
        )
        return list(db.scalars(query).all())


def run(factory, gateway, api, deadline: float | None = None, hard_stop: float | None = None) -> Counter:
    """Один прогон по всем клиентам. Возвращает счетчики исходов (без данных клиентов). Сбой одного клиента не
    останавливает остальных; недоступный ключ шифрования останавливает прогон (key_unavailable).

    deadline: момент time.monotonic(), после которого новых клиентов не начинаем (запуск из token_health делит один
    срок службы с проверкой токенов и сборщиком Google); без него RUN_DEADLINE от начала прогона.
    hard_stop: момент time.monotonic(), позже которого клиент не делает новых запросов; у каждого клиента свой предел
    CLIENT_LIMIT, ограниченный сверху hard_stop (Issue #523, collect_budget)."""
    counts = Counter()
    ids = due_clients(factory)
    started = time.monotonic()
    stop_at = deadline if deadline is not None else started + RUN_DEADLINE

    def collect(client_id) -> None:
        counts[collect_client(factory, gateway, api, client_id, Budget(CLIENT_LIMIT, hard_stop), counts)] += 1

    each_client(ids, stop_at, counts, collect, log, "метрика клиента %(client)s: ошибка %(error)s",
                "ключ шифрования токенов недоступен (TOKEN_ENC_KEY): сбор остановлен", (gateway, api),
                factory=factory, only_metrika=True)
    return counts


# исходы, которые поднимают код выхода 1: сбой у нас или прогон не дошел до всех клиентов. Предохранитель по доле
# (массовый bad_response после смены формата Метрики, как MASS_MIN в token_health) оставлен отдельной задаче;
# оповещение о сбое прогона шлет token_health (решение 118).
FAIL_OUTCOMES = ("key_unavailable", "error", "client_failed", "unreadable", "not_collected", "bad_counter",
                 "bad_metric", "bad_period", "bad_filter", "client_timeout", "sources_error", "pages_error")


def failed(counts: Counter) -> bool:
    return any(counts[k] for k in FAIL_OUTCOMES)


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    from echo_api.database import session_factory
    from echo_api.gateway import YandexGateway
    from echo_api.yandex_api import YandexApi

    try:
        counts = run(session_factory(), YandexGateway(), YandexApi())
    except Exception as e:  # noqa: BLE001 - база недоступна и т. п.: без этого прогон падал бы молча
        log.error("сбор Метрики упал: %s", type(e).__name__)
        return 1
    print("итог: " + (", ".join("%s=%d" % kv for kv in sorted(counts.items())) or "клиентов нет"))
    # сбой Яндекса, 429 и «нужно действие» не наши ошибки: на следующий прогон придут новые числа или клиент подключится
    return 1 if failed(counts) else 0


if __name__ == "__main__":
    sys.exit(main())
