"""Сборщик Яндекс Вебмастера клиентов (Issue #36, решение 117): `python -m echo_api.webmaster_collect [--client SLUG]
[--force]`. Один прогон по команде; раз в сутки запускается из token_health.main (таймер echo-token-health, решение 118;
работает, только если таймер включен: Issue #511). Описание: docs/CABINET.md, раздел «Сборщик Вебмастера».

Что делает для клиента с активным подключением Яндекса и выбранным сайтом Вебмастера, чьи права подтверждены (если
состояние в базе не «подтвержден», прогон один раз читает его у Яндекса, решение 132):
- indexing: статей опубликовано, из них в поиске, не в поиске дольше 14 дней, страниц сайта в поиске;
- search: показы, клики, средняя позиция за 28 дней с отступом 3 дня (оба края периода передаются);
- diagnostics: число проблем сайта по важности;
- queries: популярные запросы сайта (Issue #679, решение 153 предв.) в wm_query, ECHO_WM_QUERIES=0 выключает (по
  умолчанию включено), не чаще раза в 20 часов; список популярных пуст: мониторинг
  запросов (webmaster_queries, docs/STRATEGY.md, раздел 12);
- details (Issue #973, этап 2, пакет П5 OpenSEO): подробности Вебмастера в wm_snapshot, не чаще раза в 20 часов по
  каждому виду, выключатель ECHO_WM_DETAILS=off: события страниц с причиной исключения (events), образцы внешних ссылок
  (links_samples) и число внешних ссылок по дням (links_history); коды проблем диагностики (kind diagnostics) пишет
  источник diagnostics из того же ответа без лишнего вызова. Счетчики details_* без значений и адресов;
- sitemap: карту сайта читает с сайта клиента и отправляет в Вебмастер, только если ее нет в списках Вебмастера
  (такая карта получает итог known) и она изменилась, не отправлялась или прошлая отправка не удалась, не чаще
  раза в сутки (webmaster_sitemap), только с правом webmaster:verify и если клиент, давший доступ по ссылке, не
  выбрал «Только чтение» (webmaster_sitemap.may_send); остановленному клиенту и при запрете
  после восстановления базы (`restore_guard`) не отправляет;
- recrawl (Issue #2053, решение 2150): просит Яндекс обойти новую статью клиента и страницу после нашей правки, до
  webmaster_recrawl.PER_DAY в сутки; права, остановка и запрет те же, что у отправки карты;
- probe (решение 805, раздел (6)): после отказа 403 в прогоне клиента проба методов чтения Вебмастера
  (webmaster_probe): статус и код Яндекса по каждому методу в строку итога (p_*), без текстов, адресов и токена;
- article_search (Issue #608, решение 154, только при ECHO_YANDEX_ARTICLE_SEARCH=on): мониторинг запросов по адресам
  за две недели, дни сайта и наших статей (article_results.record_search), отрезки after7 и after28 статей
  (article_results.close_spans, только при установленном пороге окончательности дня). Счетчики qa_* без значений.

Правила (решение 78, AGENTS.md «Честность»):
- два прогона одного клиента и источника одновременно не идут: pg_try_advisory_lock на пару клиент+источник; занятая
  пара пропускается (busy), не ждет и не считается сбоем;
- в site_health.record и record_error передается attempted_at/started_at (начало прогона источника), после записи
  commit; отброшенная запись (в базе прогон новее) не ошибка;
- сбой одного источника не прячет другие: каждый под своим try, результат записан как error с кодом из закрытого списка;
  общий для клиента сбой (429, отвергнутый токен) останавливает остальные вызовы клиента, прежние числа остаются;
- нет данных = нет записи: пустой ответ Яндекса ничего не пишет, ноль вместо «нет данных» не ставится;
- пауза MIN_GAP не действует после нашей ошибки, а после отказа Яндекса, если он выдал новые токены (переподключение или
  плановое обновление токена по сроку);
- ответ 429: срок из Retry-After или тела хранится в wm_sync.retry_after_at, до него клиента не трогаем;
- у клиента свой предел времени (collect_budget, Issue #523, решение 124): новое чтение карты, страница выборки
  адресов и следующий источник не начинаются после срока; источник записывает сбой `timeout` (прежние числа остаются);
- токены только из connection этого клиента (connections.access), в журналы и базу не попадают; журнал клиента
  (audit_log, роль system) получает запись об отправке карты и о появлении статей не в поиске.
"""
import argparse
import logging
import re
import sys
import time
from collections import Counter
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from urllib.parse import unquote, urlsplit

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from echo_api import article_results as ar
from echo_api import connections as conns
from echo_api import crypto, service_hold, site_probe
from echo_api import metric_days as md
from echo_api import search_split as split
from echo_api import site_health as sh
from echo_api import webmaster as wm
from echo_api import webmaster_probe as wp
from echo_api import webmaster_queries as wq
from echo_api import webmaster_recrawl as wr
from echo_api import webmaster_sitemap as sm
from echo_api import wm_details as wd
from echo_api import yandex_oauth as y
from echo_api.collect_budget import CLIENT_LIMIT, SITEMAP_LIMIT, Budget, ClientTimeout
from echo_api.collect_run import each_client
from echo_api.models import AuditLog, Client, Connection, Publication, Site, SiteMetric, WmSync, YandexQaDay, now
from echo_api.publishing import restore_guard
from echo_api.yandex_api import ApiError, host_of

log = logging.getLogger("echo_api.webmaster_collect")

SOURCES = ("indexing", "search", "diagnostics")  # источники site_metric; карта сайта хранится в wm_sync
MIN_GAP = timedelta(hours=6)  # между прогонами одного клиента и источника: квоты Яндекса неизвестны (--force снимает)
RUN_DEADLINE = 25 * 60  # секунд на весь прогон: остальные клиенты в следующий раз
SEARCH_WINDOW_DAYS = 28
SEARCH_LAG_DAYS = 3  # последние дни у Яндекса неполные (SEO-INTEGRATIONS, раздел 7)
QUERIES_GAP = timedelta(hours=20)  # популярные запросы (Issue #679): раз в сутки, окно 28 дней меняется медленно
QUERIES_QA_LIMIT = 90  # секунд клиента на запасной мониторинг запросов (до 30 страниц)
DETAILS_GAP = timedelta(hours=20)  # подробности Вебмастера (Issue #973): по каждому виду раз в сутки (--force снимает)
EVENTS_PAGES = 5  # страниц событий страниц по 100 строк (500 строк), дальше truncated
LINKS_PAGES = 2  # страниц образцов внешних ссылок по 100 строк
HISTORY_DAYS = 90  # окно историй «в поиске» и «индексации» для даты реального наблюдения (Issue #607)
MIN_WAIT = 60  # секунд: минимальная пауза после 429
SEVERITY_KEYS = {"FATAL": "problems_fatal", "CRITICAL": "problems_critical", "POSSIBLE_PROBLEM": "problems_possible",
                 "RECOMMENDATION": "problems_recommendation"}
# код ApiError -> код сбоя сбора из site_health.ERROR_CODES (иное это error)
# отказ чтения права на сайт (ApiError.code) -> код сбоя сбора; остальное просто «error»
RIGHTS_REFUSAL = {"forbidden": "forbidden", "host_not_found": "not_found", "unavailable": "yandex_unavailable",
                  "bad_response": "bad_response", "rate_limited": "rate_limited", "token_rejected": "token_rejected"}
CODE_MAP = {"token_rejected": "token_rejected", "rate_limited": "rate_limited", "forbidden": "forbidden",
            "host_not_found": "not_found", "bad_response": "bad_response", "unavailable": "yandex_unavailable",
            "not_loaded": "wm_not_loaded", "not_indexed": "wm_not_indexed"}
# статус отказа отправки Sitemap -> слово для счетчика итога (белый список итога не пропускает цифры)
HTTP_WORDS = {400: "bad_request", 403: "forbidden", 404: "not_found", 405: "bad_method", 409: "conflict",
              415: "media_type", 422: "unprocessable", 500: "internal", 502: "bad_gateway", 503: "busy",
              504: "gateway_timeout"}


class Stop(Exception):
    """Остановить прогон клиента: дальнейшие вызовы заведомо провалятся (429, отвергнутый токен) или клиента трогать
    нельзя (подключение отозвано)."""

    def __init__(self, why):
        super().__init__(why)
        self.why = why


def url_key(url: str) -> tuple[str, str]:
    """Адрес страницы в виде для сравнения: имя без www, путь без косой черты на конце и в обычном виде (кириллица
    и %-коды совпадают), запрос как есть. Схема не входит: сайт Вебмастера уже задает ее."""
    parts = urlsplit(url.strip())
    path = unquote(parts.path or "/")
    if len(path) > 1:
        path = path.rstrip("/") or "/"
    return host_of(url), path + ("?" + parts.query if parts.query else "")


def pages_by_day(points: list, first: date, last: date) -> dict[date, int]:
    """{день по Москве: страниц в поиске} из строк истории «в поиске» (Issue #940) за first..last. Число это остаток, а
    не поток: из нескольких обновлений за день берется последнее по времени, строки не складываются. День, где
    последнее значение не определить (одно время с разными числами, время не разобрать) или число не целое, не
    берется: «нет данных», а не догадка. Дни, которых Яндекс не прислал, не заполняются. Строки разных показателей
    вперемешку: который из них «страниц в поиске», не знаем, дней нет."""
    if len({name for _, _, name in points}) > 1:
        return {}
    seen: dict[date, list] = {}
    for raw, value, _name in points:
        try:
            at = datetime.fromisoformat(raw)
            day = (at if at.tzinfo is None else at.astimezone(sh.MSK)).date()
        except (ValueError, OverflowError):  # дату проверил yandex_api; время не разобрать или край календаря
            at, day = None, date.fromisoformat(raw[:10])
        if first <= day <= last:
            seen.setdefault(day, []).append((at, value))
    out = {}
    for day, got in seen.items():
        if len({v for _, v in got}) > 1:
            if any(at is None or (at.tzinfo is None) != (got[0][0].tzinfo is None) for at, _ in got):
                continue
            top = max(at for at, _ in got)
            got = [(at, v) for at, v in got if at == top]
            if len({v for _, v in got}) > 1:
                continue
        value = got[0][1]
        if value == int(value):
            out[day] = int(value)
    return out


def _utc_midnight(day: date) -> datetime:
    return datetime(day.year, day.month, day.day, tzinfo=UTC)


class ClientRun:
    """Один прогон одного клиента. Токен берется лениво и один раз: сбой получения токена общий для источников."""

    def __init__(self, factory, gateway, api, fetch, client_id, host_id, site_url, clock, counts, force, budget=None):
        self.factory, self.gateway, self.api, self.fetch = factory, gateway, api, fetch
        self.budget = budget or Budget(CLIENT_LIMIT)  # предел времени клиента (Issue #523, решение 124)
        self.client_id, self.host_id, self.site_url = client_id, host_id, site_url
        self.clock, self.counts, self.force = clock, counts, force
        self.subject = sh.norm_subject(host_id)
        self._token = None
        self._issued = None  # поколение токенов Яндекса, с которым взят _token (webmaster_queries.generation)
        self._stop = None
        self._after = []  # действия после удачной записи источника (история по дням, журнал клиента)
        self._forbidden = False  # в этом прогоне Яндекс ответил отказом 403: после чтений идет проба методов

    # ---- токен и блокировка ----

    def token(self) -> str:
        if self._stop is not None:
            raise Stop(self._stop)
        if self._token is None:
            with self.factory() as db:
                conn = conns.get(db, self.client_id)
                if conn is None or conn.status != "active":
                    self._stop = "not_active"
                    raise Stop(self._stop)
                try:
                    token, used = conns.access(db, conn, self.gateway)
                except conns.TemporaryError:
                    raise ApiError("unavailable") from None
                except crypto.KeyUnavailable:
                    raise
                except crypto.CryptoError:
                    self._stop = "unreadable"
                    raise Stop(self._stop) from None
                except y.OAuthError:  # отозвано или отказ по существу: статус уже выставлен, клиента не трогаем
                    self._stop = "not_active"
                    raise Stop(self._stop) from None
                self._issued = wq.generation(db, self.client_id, used)  # токен сменился после access: None
            self._token = token
        return self._token

    @contextmanager
    def lock(self, source: str):
        """pg_try_advisory_lock на пару клиент+источник (решение 78). Сессионная блокировка на своем соединении."""
        key = "echo:wm:%s:%s" % (self.client_id, source)
        engine = self.factory.kw["bind"]
        with engine.connect() as lock:
            got = bool(lock.scalar(text("SELECT pg_try_advisory_lock(hashtextextended(:k, 0))"), {"k": key}))
            lock.commit()
            try:
                yield got
            finally:
                if got:
                    lock.execute(text("SELECT pg_advisory_unlock(hashtextextended(:k, 0))"), {"k": key})
                    lock.commit()

    # ---- запись результата ----

    def _error(self, source: str, code: str, started: datetime) -> None:
        with self.factory() as db:
            sh.record_error(db, self.client_id, source, self.subject, code, started_at=started)
            db.commit()  # после отброшенной записи сессия остается в транзакции без блокировок
        if source == "diagnostics":
            self._snapshot_error("diagnostics", code, started)  # снимок кодов проблем: прежние данные остаются

    def _snapshot_error(self, kind: str, code: str, started: datetime) -> None:
        """Неудачная попытка в wm_snapshot (wm_details.record_error): прежний снимок того же сайта остается. Сбой этой
        записи ничего не отнимает у остальных шагов."""
        try:
            with self.factory() as db:
                wd.record_error(db, self.client_id, kind, self.host_id, code, started)
                db.commit()
        except Exception as e:  # noqa: BLE001 - запись снимка не роняет клиента
            log.error("Вебмастер, снимок %s: запись сбоя не удалась (%s)", kind, type(e).__name__)
            self.counts["details_store_error"] += 1

    def _snapshot_ok(self, kind: str, items: dict, api_count, truncated: bool, started: datetime) -> bool:
        try:
            with self.factory() as db:
                ok = wd.record_ok(db, self.client_id, kind, self.host_id, items, api_count, truncated, started)
                db.commit()
        except Exception as e:  # noqa: BLE001 - запись снимка не роняет клиента, прежний снимок остается
            log.error("Вебмастер, снимок %s: запись не удалась (%s)", kind, type(e).__name__)
            self.counts["details_store_error"] += 1
            return False
        if not ok:
            self.counts["details_older"] += 1  # в базе снимок новее (параллельный прогон): не ошибка
        return ok

    def _write(self, source, data, started, period=(None, None)) -> bool:
        with self.factory() as db:
            try:
                ok = sh.record(db, self.client_id, source, self.subject, data, period_from=period[0],
                               period_to=period[1], attempted_at=started)
            except sh.MetricError as e:
                db.rollback()
                log.warning("Вебмастер, источник %s: числа не приняты (%s)", source, e)
                sh.record_error(db, self.client_id, source, self.subject, "bad_response", started_at=started)
                db.commit()
                self.counts[source + "_rejected"] += 1
                return False
            db.commit()
            return ok

    def _hold(self, seconds) -> None:
        with self.factory() as db:
            sm.ensure(db, self.client_id, self.subject)
            sm.hold(db, self.client_id, max(MIN_WAIT, seconds or 0), self.clock())

    def _detail(self, prefix: str, e: ApiError) -> None:
        """Диагностика отказа 403 (Issue #758): счетчик «<префикс>_<метка>» (метка: код ошибки Яндекса строчными
        буквами, без значений и секретов; итог token-health-run пропускает только [a-z_]{1,40}), чтобы по строке итога
        видеть, какой именно ответ Яндекса стоит за «forbidden»."""
        detail = getattr(e, "detail", None)
        if isinstance(detail, str) and re.fullmatch(r"[a-z_]{1,24}", detail):
            self.counts[(prefix + "_" + detail)[:40]] += 1

    def _failed(self, source: str, e: ApiError, started: datetime) -> None:
        code = CODE_MAP.get(e.code, "error")
        self._forbidden = self._forbidden or e.code == "forbidden"
        self._error(source, code, started)
        self.counts["%s_%s" % (source, code)] += 1
        self._detail("%s_%s" % (source, code), e)
        if e.code == "rate_limited":
            self._hold(e.retry_after)
            self._stop = "rate_limited"
            raise Stop(self._stop)
        if e.code == "token_rejected":  # статус подключения решает ежедневная проверка (token_health), не сборщик
            self._stop = "token_rejected"
            raise Stop(self._stop)

    def stored(self, source: str, produce) -> None:
        """Один источник site_metric под блокировкой. produce(started) -> (данные, период) или None (данных нет)."""
        self.budget.check()  # время клиента вышло: новый источник не начинаем (ClientTimeout, без записи сбоя)
        with self.lock(source) as got:
            if not got:
                self.counts["busy"] += 1
                return
            started = self.clock()
            with self.factory() as db:
                last = db.get(SiteMetric, (self.client_id, source))
                recent = last is not None and last.subject == self.subject and started - last.attempted_at < MIN_GAP
                if recent and last.status == "error" and last.error == "error":
                    recent = False  # наша ошибка (база перезапускалась), Яндекс ни при чем: паузы нет (Issue #1777)
                if recent and last.status == "error" and self._renewed_after(db, last.attempted_at):
                    recent = False  # после сбоя клиент заново подключил Яндекс: читаем сразу (решение 805, (6))
                    self.counts["renewed"] += 1
            if recent and not self.force:
                self.counts["recent"] += 1
                return
            self._after = []
            try:
                result = produce(started)
            except ApiError as e:
                self._failed(source, e, started)
                return
            except ClientTimeout:
                self._error(source, "timeout", started)  # прежние числа и их дата остаются
                self.counts[source + "_timeout"] += 1
                raise
            except (Stop, crypto.KeyUnavailable):
                raise
            except Exception as e:  # noqa: BLE001 - ошибка в нашем коде не должна ронять остальные источники и клиентов
                log.error("Вебмастер, источник %s: ошибка %s", source, type(e).__name__)
                self.counts["error"] += 1
                self._error(source, "error", started)
                return
            if result is None:
                self.counts[source + "_empty"] += 1  # Яндекс ответил без чисел: строку не трогаем, нуля не пишем
                return
            data, period = result
            after, self._after = self._after, []
            if self._write(source, data, started, period):
                self.counts[source + "_ok"] += 1
                for action in after:
                    action()  # сигнал в журнал только после того, как числа легли
            else:
                self.counts[source + "_older"] += 1

    def _renewed_after(self, db: Session, at: datetime) -> bool:
        """Яндекс выдал новые токены (повторное подключение или обновление) после попытки at: пауза MIN_GAP после
        сбоя к новому токену не относится, иначе чтение после переподключения ждало бы до 6 часов."""
        renewed = db.scalar(select(Connection.refreshed_at).where(Connection.client_id == self.client_id,
                                                                  Connection.provider == conns.PROVIDER))
        return renewed is not None and renewed > at

    # ---- источники ----

    def indexing(self, started: datetime):
        token = self.token()
        pages = self.api.webmaster_summary(token, self.host_id)["searchable_pages"]
        with self.factory() as db:
            rows = db.execute(
                select(Publication.url, Publication.published_at).where(
                    Publication.client_id == self.client_id, Publication.channel == "site",
                    Publication.status == "published", Publication.url.is_not(None))
            ).all()
            previous = db.get(SiteMetric, (self.client_id, "indexing"))
            prev_late = ((previous.data or {}).get("articles_not_in_search_14d")
                         if previous is not None and previous.status == "ok" and previous.subject == self.subject
                         else None)
            from echo_api import page_watch  # здесь, а не наверху: page_watch берет отсюда url_key

            pages_watched = page_watch.watched(db, self.client_id)  # проверка страниц (решение 1344): нужна вся выборка
            # прежняя дата реального наблюдения (тот же сайт): если истории сейчас не получены, она остается
            carry = previous.period_to if previous is not None and previous.subject == self.subject else None
        host = host_of(wm.origin_of(self.host_id) or "")
        mine = {}  # свои статьи этого сайта Вебмастера (на другом имени сайта данных Вебмастера нет)
        for url, at in rows:
            if host and host_of(url) == host:
                key = url_key(url)
                if key not in mine or (at is not None and (mine[key] is None or at < mine[key])):
                    mine[key] = at
        in_search = late = None
        if mine or pages_watched:
            try:
                listing = self.api.webmaster_in_search_urls(token, self.host_id, check=self.budget.check)
            except ApiError as e:
                if e.code in ("rate_limited", "token_rejected"):
                    raise
                # путь выборки не входит в реестр и не проверен: его сбой не отнимает у источника остальные числа
                self.counts["indexing_listing_" + CODE_MAP.get(e.code, "error")] += 1
                listing = {"urls": [], "total": None, "complete": False}
            if listing["complete"]:  # неполная выборка отсутствие адреса не доказывает: «нет данных»
                present = {url_key(u) for u in listing["urls"]}
                if pages_watched:
                    self._page_index(present, host, started)
            if listing["complete"] and mine:
                self._article_index(present, host, started)
                in_search = sum(1 for k in mine if k in present)
                limit = timedelta(days=sh.LATE_DAYS)
                late = sum(1 for k, at in mine.items() if k not in present and at is not None
                           and started - at >= limit)
                if pages is not None and pages < in_search:
                    pages = None  # сводка отстает от выборки: числа не согласованы, страниц не заявляем
                    self.counts["indexing_pages_inconsistent"] += 1
        data = {"articles_published": len(mine), "articles_in_search": in_search,
                "articles_not_in_search_14d": late, "pages_in_search": pages}
        if late and (prev_late is None or late > prev_late):
            self._after.append(lambda: self._journal("webmaster.not_in_search",
                                                     {"articles": late, "days": sh.LATE_DAYS}))
        return data, (None, self._real_to(token, started, carry, pages))

    def _real_to(self, token: str, started: datetime, carry: datetime | None, pages: int | None) -> datetime | None:
        """Дата последнего реального наблюдения Вебмастера (полночь UTC) по двум историям, «в поиске» и «индексации»:
        последний день с ненулевым значением, из двух дат берется поздняя (одна живая история доказывает, что Яндекс
        отдает данные). Пишется в period_to источника indexing: по ней свежесть считает site_health, а не по дате
        запроса (Issue #607). Историй не получили (сбой, пусты, без ненулевых дней, вышло время клиента): остается
        прежняя дата того же сайта (carry), а если ее нет, то None, и свежесть считается по дате сбора, как раньше;
        выдуманной даты и нуля нет. Сбой одной истории числа источника не отнимает; 429 и отвергнутый токен
        останавливают клиента, как у остальных вызовов."""
        end = started.date()
        begin = end - timedelta(days=HISTORY_DAYS)
        last = None
        for kind in ("in_search", "indexing"):
            if self.budget.expired():  # источник дозавершается без новых вызовов (как сводка и выборка)
                self.counts["history_skipped_timeout"] += 1
                break
            try:
                points = self.api.webmaster_history(token, self.host_id, kind, begin, end)
            except ApiError as e:
                if e.code in ("rate_limited", "token_rejected"):
                    raise
                self.counts["history_%s_%s" % (kind, CODE_MAP.get(e.code, "error"))] += 1
                continue
            if kind == "in_search":
                self._past_pages(points, begin, end, pages)
            real = [d[:10] for d, v, _ in points if v > 0 and begin.isoformat() <= d[:10] <= end.isoformat()]
            if not real:
                self.counts["history_%s_no_real_days" % kind] += 1
                continue
            last = max(last, max(real)) if last else max(real)
        found = None if last is None else _utc_midnight(date.fromisoformat(last))
        if carry is not None and (found is None or carry > found):
            return carry  # давнее известное наблюдение не стирается пустым ответом
        return found

    def _past_pages(self, points: list, begin: date, end: date, pages: int | None) -> None:
        """Число страниц в поиске за прошлые дни из той же истории (Issue #940): лишнего вызова нет, пишется в историю
        по дням после того, как легли нынешние числа (site_health.remember_past). Сегодняшний день не берется: его
        точка это сам сбор. По статьям прошлых дней Яндекс не знает: этих чисел в точке нет. Нули в конце истории, когда
        сводка страницы видит, это застывшая история (Issue #607), а не пустой поиск: они не пишутся. История из одних
        нулей при такой сводке не дает ни одного дня."""
        days = pages_by_day(points, begin, min(end, self.clock().astimezone(sh.MSK).date() - timedelta(days=1)))
        if pages != 0:
            real = max((day for day, n in days.items() if n), default=None)
            days = {day: n for day, n in days.items() if real is not None and day <= real}
        if not days:
            return
        last = days[max(days)]
        if pages is not None and abs(pages - last) * 10 > max(pages, last):
            self.counts["index_history_differs"] += 1  # история и сводка расходятся больше чем на десятую часть

        def write():
            past = {day: {"pages_in_search": n} for day, n in days.items()}
            self.counts["index_history_days"] += sh.remember_past(self.factory, self.client_id, "indexing",
                                                                  self.subject, past, self.clock())

        self._after.append(write)

    def _article_index(self, present: set, host: str, started: datetime) -> None:
        """Состояние каждой вышедшей статьи в поиске Яндекса для экрана «Вышедшие» (Issue #453). Только при полной
        выборке. Сбой записи не отнимает у источника остальные числа."""
        try:
            with self.factory() as db:
                ar.record_index(db, self.client_id, self.subject, host, present, url_key, started)
        except Exception as e:  # noqa: BLE001 - числа сайта важнее; значения в журнал не пишем
            log.error("Вебмастер, индексация статей: запись состояния упала (%s)", type(e).__name__)
            self.counts["indexing_articles_error"] += 1

    def _page_index(self, present: set, host: str, started: datetime) -> None:
        """Состояние страниц карты сайта в поиске Яндекса (решение 1344). Сбой записи не отнимает у источника числа."""
        from echo_api import page_watch

        try:
            with self.factory() as db:
                page_watch.record_yandex(db, self.client_id, present, host, started)
        except Exception as e:  # noqa: BLE001 - числа сайта важнее; значения в журнал не пишем
            log.error("Вебмастер, страницы в поиске: запись состояния упала (%s)", type(e).__name__)
            self.counts["indexing_pages_error"] += 1

    def _journal(self, action: str, detail: dict, object_id: str = "", at: datetime | None = None) -> None:
        """Журнал клиента (роль system): без токенов, адресов и текстов."""
        with self.factory() as db:
            db.add(AuditLog(client_id=self.client_id, actor_user_id=None, actor_role="system", action=action,
                            object_id=object_id, detail=detail, created_at=at or now()))
            db.commit()

    def search(self, started: datetime):
        token = self.token()
        end = started.date() - timedelta(days=SEARCH_LAG_DAYS)
        begin = end - timedelta(days=SEARCH_WINDOW_DAYS - 1)
        got = self.api.webmaster_search_history(token, self.host_id, begin, end)
        shows = got.get("TOTAL_SHOWS")
        if not shows:
            return None  # дней нет: нет данных, а не ноль показов
        days = [d for d in shows if begin.isoformat() <= d <= end.isoformat()]
        if not days:
            return None
        impressions = sum(shows[d] for d in days)
        clicks = got.get("TOTAL_CLICKS")
        clicks_sum = sum(clicks[d] for d in days) if clicks and all(d in clicks for d in days) else None
        pos = got.get("AVG_SHOW_POSITION")
        position = None
        if pos and impressions > 0:  # среднее по дням с весом показов; день без позиции не угадываем
            weighted = [(shows[d], pos[d]) for d in days if d in pos and shows[d] > 0]
            weight = sum(w for w, _ in weighted)
            if weight > 0 and len(weighted) == sum(1 for d in days if shows[d] > 0):
                avg = sum(w * p for w, p in weighted) / weight
                position = round(avg, 2) if avg >= 1 else None  # позиция меньше 1 не бывает: не выдаем
        data = {"impressions": round(impressions), "clicks": None if clicks_sum is None else round(clicks_sum),
                "avg_position": position}
        # числа одного дня из того же ответа (Issue #643, metric_days): без лишнего вызова, только присланные дни,
        # пишутся после того, как легло окно (отдельной транзакцией: сбой их записи окно не отменяет); непонятный
        # ответ (показатель пропал целиком, md.search_history_whole) дней не пишет, их догрузит задание дня
        if md.search_history_whole(got):
            per_day = md.days_from_search_history(got, begin, end)
            self._after.append(lambda: md.remember_days_safely(self.factory, self.client_id, "search", self.subject,
                                                               per_day, "observed", self.clock()))
        # период только по дням, которые Яндекс прислал: последние дни бывают неполными или не пришедшими, а
        # отсутствующий день нулем не считаем (подпись «28 дней» над суммой за меньшее число дней была бы ложной)
        first, last = min(days), max(days)
        return data, (_utc_midnight(date.fromisoformat(first)), _utc_midnight(date.fromisoformat(last)))

    def diagnostics(self, started: datetime):
        got = self.api.webmaster_diagnostics(self.token(), self.host_id)
        if isinstance(got.get("problems"), list):  # коды проблем из того же ответа (Issue #973): без лишнего вызова
            if self._snapshot_ok("diagnostics", {"problems": got["problems"], "bad_codes": got.get("bad_codes") or 0},
                                 None, False, started):
                self.counts["details_diagnostics_ok"] += 1
        if not got["checked"]:
            return None  # Яндекс ничего не проверил: нуля мы не знаем
        unchecked = got.get("unchecked", ())
        # важность с непроверенными проблемами: найденное число остается (не меньше), нуль заменяется «нет данных»
        data = {SEVERITY_KEYS[k]: (None if k in unchecked and not got[k] else got[k]) for k in SEVERITY_KEYS}
        if all(v is None for v in data.values()):
            return None
        return data, (None, None)

    def details(self) -> None:
        """Подробности Вебмастера (Issue #973, этап 2): события страниц, образцы внешних ссылок и их число по дням в
        wm_snapshot. Не site_metric: свой замок details, своя пауза DETAILS_GAP (20 часов от последней попытки по
        виду для этого сайта Вебмастера, --force снимает), свои исходы details_*. Три чтения, каждое под своим try: сбой
        одного не прячет другие. Перед каждым вызовом проверяется время клиента (budget.check, также перед каждой
        страницей). 429 и отвергнутый токен останавливают клиента, как у остальных вызовов; 403 это код forbidden («нет
        права»), 404 сайта это not_found, прочее по CODE_MAP; прежний снимок того же сайта остается. Адреса источников
        ссылок никогда не запрашиваются."""
        self.budget.check()
        with self.lock("details") as got:
            if not got:
                self.counts["busy"] += 1
                return
            for kind, read in (("events", self._read_events), ("links_samples", self._read_links),
                               ("links_history", self._read_history)):
                self._detail_kind(kind, read)

    def _detail_kind(self, kind: str, read) -> None:
        self.budget.check()  # время клиента вышло: новое чтение не начинаем (ClientTimeout, без записи сбоя)
        started = self.clock()
        with self.factory() as db:
            last = wd.last_attempt(db, self.client_id, kind, self.host_id)
        if last is not None and started - last < DETAILS_GAP and not self.force:
            self.counts["details_recent"] += 1
            return
        try:
            token = self.token()
            items, api_count, truncated = read(token)
        except ApiError as e:
            code = CODE_MAP.get(e.code, "error")
            self._snapshot_error(kind, code, started)
            self.counts["details_" + code] += 1
            self._detail("details_" + code, e)
            if e.code == "rate_limited":
                self._hold(e.retry_after)
                self._stop = "rate_limited"
                raise Stop(self._stop) from None
            if e.code == "token_rejected":  # статус подключения решает ежедневная проверка (token_health)
                self._stop = "token_rejected"
                raise Stop(self._stop) from None
            return
        except ClientTimeout:
            self._snapshot_error(kind, "timeout", started)  # прежний снимок и его дата остаются
            self.counts["details_timeout"] += 1
            raise
        except (Stop, crypto.KeyUnavailable):
            raise
        except Exception as e:  # noqa: BLE001 - ошибка в нашем коде не должна ронять остальные виды и клиентов
            log.error("Вебмастер, подробности %s: ошибка %s", kind, type(e).__name__)
            self.counts["error"] += 1
            self.counts["details_error"] += 1
            self._snapshot_error(kind, "error", started)
            return
        if self._snapshot_ok(kind, items, api_count, truncated, started):
            self.counts["details_ok"] += 1
        if truncated:
            self.counts["details_truncated"] += 1  # прочитали не все, что предлагал Яндекс: предел страниц

    def _read_events(self, token: str):
        got = self.api.webmaster_events(token, self.host_id, pages=EVENTS_PAGES, check=self.budget.check)
        rows, foreign, repeats = wd.own_events(got["rows"], self._yandex_host())
        self.counts["details_foreign"] += foreign
        items = {"rows": rows, "foreign": foreign, "bad": got.get("bad") or 0,
                 "duplicates": repeats + (got.get("repeats") or 0)}
        return items, got.get("count"), bool(got.get("truncated"))

    def _read_links(self, token: str):
        got = self.api.webmaster_links_samples(token, self.host_id, pages=LINKS_PAGES, check=self.budget.check)
        rows, foreign = wd.own_links(got["rows"], self._yandex_host())
        self.counts["details_foreign"] += foreign
        return {"rows": rows, "foreign": foreign, "bad": got.get("bad") or 0}, got.get("count"), \
            bool(got.get("truncated"))

    def _read_history(self, token: str):
        self.budget.check()
        got = self.api.webmaster_links_history(token, self.host_id)
        return {"points": got["points"], "bad": got.get("bad") or 0}, None, False

    def queries(self) -> None:
        """Популярные запросы сайта (Issue #679, решение 153 предв.): снимок до 500 запросов за то же окно, что у
        источника search (28 дней с отступом 3 дня); оно пусто: за период Яндекса (неделя); пусто и там: из мониторинга
        запросов (две недели, предел времени QUERIES_QA_LIMIT). Пишется в wm_query, не site_metric: свой замок, своя
        пауза (QUERIES_GAP), свои исходы queries_* в итоге (без запросов и чисел, решение 110). 429 и отвергнутый токен
        останавливают клиента, как у остальных вызовов; прочий сбой пишет код, прежний снимок остается."""
        self.budget.check()
        with self.lock("queries") as got:
            if not got:
                self.counts["busy"] += 1
                return
            started = self.clock()
            with self.factory() as db:
                last = wq.last_attempt(db, self.client_id, self.host_id)
            if last is not None and started - last < QUERIES_GAP and not self.force:
                self.counts["queries_recent"] += 1
                return
            end = started.date() - timedelta(days=SEARCH_LAG_DAYS)
            begin = end - timedelta(days=SEARCH_WINDOW_DAYS - 1)
            period, asked_qa = (begin, end), False
            try:
                got_rows = self.api.webmaster_popular_queries(self.token(), self.host_id, begin, end)
                if not got_rows["rows"]:
                    # 18.12.2026 за 28 дней ни у одного сайта не осталось запросов, хотя показы у сайта есть. Справочник
                    # описывает этот список за последнюю неделю, поэтому второй вопрос без дат.
                    self.counts["queries_retry_no_shows" if got_rows["listed"] else "queries_retry_no_rows"] += 1
                    self.budget.check()
                    got_rows = self.api.webmaster_popular_queries(self.token(), self.host_id)
                    period = (None, None)  # дат мы не называли: период только из ответа
                    self.counts["queries_week" if got_rows["rows"] else "queries_week_no_shows" if got_rows["listed"]
                                else "queries_week_no_rows"] += 1
                if not got_rows["rows"]:
                    # 24.12.2026 список пуст за оба периода у обоих сайтов, а мониторинг по адресам на них же
                    # отвечает: спрашиваем его по запросам. Сбой здесь это сбой сбора (прежний снимок остается).
                    asked_qa = True
                    self.budget.check()
                    got_rows = self.api.webmaster_query_analytics_queries(
                        self.token(), self.host_id, check=self.budget.child(QUERIES_QA_LIMIT).check)
                    self.counts["queries_qa" if got_rows["rows"] else "queries_qa_no_shows" if got_rows["listed"]
                                else "queries_qa_no_rows"] += 1
                    self.counts["queries_qa_partial"] += int(bool(got_rows["partial"]))  # прочитан не весь список
            except ApiError as e:
                code = e.code if e.code in ("not_indexed", "not_loaded") else CODE_MAP.get(e.code, "error")
                if asked_qa:
                    self.counts["queries_qa_" + ("bad_request" if e.code == "bad_request" else "failed")] += 1
                self._queries_error(code, started)
                if e.code == "rate_limited":
                    self._hold(e.retry_after)
                    self._stop = "rate_limited"
                    raise Stop(self._stop) from None
                if e.code == "token_rejected":
                    self._stop = "token_rejected"
                    raise Stop(self._stop) from None
                return
            except ClientTimeout:
                if asked_qa:
                    self.counts["queries_qa_timeout"] += 1
                    self.budget.check()  # вышло время всего клиента: останавливаемся, как у остальных шагов
                    self._queries_error("timeout", started)  # вышел только предел мониторинга: следующие шаги идут
                    return
                raise
            except (Stop, crypto.KeyUnavailable):
                raise
            except Exception as e:  # noqa: BLE001 - ошибка в нашем коде не должна ронять клиента
                log.error("Вебмастер, запросы: ошибка %s", type(e).__name__)
                self.counts["error"] += 1
                self._queries_error("error", started)
                return
            try:
                with self.factory() as db:
                    outcome = wq.record(db, self.client_id, self.host_id, got_rows, period, started,
                                        issued=self._issued)
                    db.commit()
            except (Stop, crypto.KeyUnavailable, ClientTimeout):
                raise
            except Exception as e:  # noqa: BLE001 - запись снимка не роняет остальные шаги клиента (приемка PR 699, С4)
                log.error("Вебмастер, запросы: запись не удалась (%s)", type(e).__name__)
                self.counts["error"] += 1
                self._queries_error("error", started)
                return
            self.counts["queries_" + outcome] += 1
            if outcome in ("ok", "empty"):
                named = (wq._day(got_rows.get("date_from")), wq._day(got_rows.get("date_to")))
                if named == (None, None):  # пусто за все окна: так и пишем про первое из них
                    named = period if got_rows["rows"] else (begin, end)
                self._split(split.LAST, named, got_rows["rows"], started.date())
                if asked_qa:
                    self._split_days(got_rows, started.date())
                self._split_months(started.date())

    def _split(self, span: str, period: tuple, rows: list, today: date | None = None) -> None:
        """Сколько из этих строк про название компании (search_split, Issue #2055): в базу идут только четыре числа.
        today: день сбора, с ним стираются дни старше срока, даже когда новых нет.
        Сбой счета не трогает ни снимок запросов, ни остальные шаги."""
        try:
            with self.factory() as db:
                numbers, reason = split.measure(db, self.client_id, rows)
                if span != split.LAST:
                    if not numbers:  # месяца Яндекс не дал: складываем из накопленных дней
                        summed = split.month_of_days(db, self.client_id, self.host_id, *period)
                        if summed is not None:
                            (period, numbers), reason = summed, "ok"
                    if split.keep_part(db, self.client_id, span, self.host_id, numbers):
                        self.counts["split_kept"] += 1
                        return
            with self.factory() as db:
                refused = wq._writable(db, self.client_id, self._issued)
                if refused is None and today is not None:
                    split.drop_old_days(db, self.client_id, today)
                outcome = refused or split.put_yandex(db, self.client_id, span, self.host_id, period, numbers, reason)
                db.commit()
            self.counts["split_" + outcome] += 1
        except Exception as e:  # noqa: BLE001 - текст ошибки мог бы назвать запрос: только ее класс
            log.error("Вебмастер, запросы по названию: ошибка %s", type(e).__name__)
            self.counts["split_failed"] += 1

    def _split_days(self, got: dict, today: date) -> None:
        """Дни мониторинга запросов: из них складывается месяц, за который Яндекс запросов не дает."""
        try:
            with self.factory() as db:
                days, mark = split.daily(db, self.client_id, got, today)
            if not days:
                return
            with self.factory() as db:
                refused = wq._writable(db, self.client_id, self._issued)
                if refused is None:
                    split.put_days(db, self.client_id, self.host_id, days, mark, today)
                db.commit()
            self.counts["split_days" if refused is None else "split_" + refused] += 1
        except Exception as e:  # noqa: BLE001 - как в _split: только класс ошибки
            log.error("Вебмастер, запросы по дням: ошибка %s", type(e).__name__)
            self.counts["split_failed"] += 1

    def _split_months(self, today: date) -> None:
        """То же за закончившиеся месяцы, которых еще нет: по одному чтению на месяц."""
        try:
            with self.factory() as db:
                due = split.months_due(db, self.client_id, "yandex", today)
            for span, (first, last) in due:
                self.budget.check()
                got = self.api.webmaster_popular_queries(self.token(), self.host_id, first, last)
                named = (wq._day(got.get("date_from")), wq._day(got.get("date_to")))
                if named not in ((None, None), (first, last)):  # Яндекс ответил за другие дни: это не числа месяца
                    self.counts["split_other_days"] += 1
                    got = {"rows": []}  # месяц без чисел: повторим, пока он свежий, как любую неудачу
                self._split(span, (first, last), got["rows"])
        except ApiError as e:
            self.counts["split_api_error"] += 1
            if e.code == "rate_limited":
                self._hold(e.retry_after)
            if e.code in ("rate_limited", "token_rejected"):
                self._stop = e.code
                raise Stop(self._stop) from None
        except (Stop, crypto.KeyUnavailable, ClientTimeout):
            raise
        except Exception as e:  # noqa: BLE001 - дополнение не роняет остальные шаги клиента
            log.error("Вебмастер, запросы по названию за месяц: ошибка %s", type(e).__name__)
            self.counts["split_failed"] += 1

    def _queries_error(self, code: str, started: datetime) -> None:
        with self.factory() as db:
            # токен не взят (Яндекс не выдал, сбой до вызова): данных Яндекса в записи нет, поколение текущее
            issued = self._issued if self._token is not None else wq.generation(db, self.client_id)
            wq.record_error(db, self.client_id, self.host_id, code, started, issued=issued)
            db.commit()
        self.counts["queries_" + code] += 1

    def article_search(self) -> None:
        """Мониторинг запросов по адресам (Issue #608, решение 154): одно полное чтение двух недель и запись дней.
        Отрезки статей решает close_yandex_spans после всех шагов клиента, в том числе после отказа (приемка PR 690,
        С3). Не site_metric: сбой не трогает числа сайта; 429 и отвергнутый токен останавливают клиента, как у
        остальных вызовов. Не чаще MIN_GAP (6 часов, по последнему полному чтению; --force снимает). В строку итога
        идут только исходы и возрасты дней (решение 133), число адресов и найденных статей только в закрытый журнал
        службы."""
        self.budget.check()
        with self.lock("article_search") as got:
            if not got:
                self.counts["busy"] += 1
                return
            started = self.clock()
            with self.factory() as db:
                last = db.scalar(select(func.max(YandexQaDay.read_at)).where(YandexQaDay.client_id == self.client_id,
                                                                             YandexQaDay.subject == self.subject))
            if last is not None and started - last < MIN_GAP and not self.force:
                self.counts["qa_recent"] += 1
                return
            token = self.token()
            try:
                listing = self.api.webmaster_query_analytics_urls(token, self.host_id, check=self.budget.check)
            except ApiError as e:
                self.counts["qa_" + (e.code if e.code == "bad_request" else CODE_MAP.get(e.code, "error"))] += 1
                if e.code == "rate_limited":
                    self._hold(e.retry_after)
                    self._stop = "rate_limited"
                    raise Stop(self._stop) from None
                if e.code == "token_rejected":
                    self._stop = "token_rejected"
                    raise Stop(self._stop) from None
                return
            except ClientTimeout:
                self.counts["qa_timeout"] += 1
                raise
            self.counts["qa_ok" if listing["complete"] else "qa_incomplete_listing"] += 1
            self.counts["qa_dupes_seen"] += int(bool(listing["dupes"]))  # клиентов с повторами между страницами
            try:
                with self.factory() as db:
                    got, detail = ar.record_search(db, self.client_id, self.subject, self._yandex_host(), listing,
                                                   started, url_key)
            except Exception as e:  # noqa: BLE001 - запись дней не должна отнимать у клиента карту сайта
                log.error("Вебмастер, мониторинг запросов: запись упала (%s)", type(e).__name__)
                self.counts["qa_store_error"] += 1
                return
            self._merge(got)
            # Закрытый журнал службы (в token-health-run не уходит: метка не из белого списка, решение 133)
            log.info("Вебмастер, мониторинг запросов, подробно: %s", ", ".join(
                "%s=%d" % kv for kv in sorted({"count": listing["count"] or 0, "unique": listing["unique"],
                                               "rows": listing["rows"], "pages": listing["pages"],
                                               "dupes": listing["dupes"], **detail}.items())))

    def _yandex_host(self) -> str:
        return host_of(wm.origin_of(self.host_id) or "")

    def _merge(self, got: Counter) -> None:
        for key, value in got.items():
            if key.endswith("_age"):  # возраст дня: по клиентам берется наибольший, не сумма
                self.counts[key] = max(self.counts[key], value)
            else:
                self.counts[key] += value

    def close_yandex_spans(self) -> None:
        """Решить отрезки Яндекса по базе (без вызовов Яндекса). Вызывается после шагов клиента всегда: и при отказе
        чтения (403, bad_response, пропуск по правам), и при исчерпанном времени клиента, иначе отрезки навсегда
        оставались бы pending с прошедшей датой готовности (приемка PR 690, С3)."""
        try:
            with self.factory() as db:
                self._merge(ar.close_spans(db, self.client_id, self.subject, self._yandex_host(),
                                           self.clock().astimezone(UTC).date()))
        except Exception as e:  # noqa: BLE001 - сбой записи отрезков не отменяет остальные шаги прогона
            log.error("Вебмастер, отрезки Яндекса: запись упала (%s)", type(e).__name__)
            self.counts["qa_store_error"] += 1

    def sitemap(self) -> None:
        """Прочитать карту, при необходимости отправить в Вебмастер (запись в аккаунт клиента). Не site_metric."""
        self.budget.check()
        with self.lock("sitemap") as got:
            if not got:
                self.counts["busy"] += 1
                return
            at = self.clock()
            origin = wm.origin_of(self.host_id)
            with self.factory() as db:
                row = sm.ensure(db, self.client_id, self.subject)
                if row.retry_after_at is not None and at < row.retry_after_at:
                    self.counts["sitemap_rate_limit_wait"] += 1
                    return
                if (not self.force and row.read_status == "ok" and row.read_at is not None
                        and at - row.read_at < MIN_GAP):
                    self.counts["sitemap_recent"] += 1  # сайт клиента не читаем чаще, чем источники Яндекса
                    return
                db.rollback()  # на время запросов к сайту клиента транзакция не держится
                try:
                    found = sm.read(origin, self.fetch, self.budget.child(SITEMAP_LIMIT))
                except ClientTimeout:  # чтение карты не уложилось в предел: прежний хеш и дата чтения остаются
                    row = db.get(WmSync, self.client_id, populate_existing=True)
                    sm.note_read_failed(db, row, "timeout")
                    self.counts["sitemap_read_timeout"] += 1
                    raise
                except sm.SitemapError as e:
                    row = db.get(WmSync, self.client_id, populate_existing=True)
                    sm.note_read_failed(db, row, e.code)
                    self.counts["sitemap_read_" + e.code] += 1
                    return
                row = db.get(WmSync, self.client_id, populate_existing=True)
                sm.note_read(db, row, found, at)
                action, why = sm.decide(row, found, at)
                self.counts["sitemap_" + why] += 1
                if action != "submit":
                    return
                blocked = self._blocked(db)
                if blocked not in (None, "permission_missing"):  # без права на запись списки прочитать можно
                    self.counts["sitemap_" + blocked] += 1
                    return
            known, listed = self._known(found.url)
            if known:
                with self.factory() as db:
                    refused = db.get(WmSync, self.client_id).submit_status not in (None, "ok", "known")
                    sm.finish(db, self.client_id, "known", found.digest)
                    db.commit()
                if refused:  # отказы до этого и после него не подряд (client_asks)
                    self._journal("webmaster.sitemap_known", {}, found.digest[:12])
                return
            with self.factory() as db:  # пока читали списки, доступ могли отозвать: проверяем прямо перед записью
                blocked = self._blocked(db)
                if blocked is not None:
                    self.counts["sitemap_" + blocked] += 1
                    if blocked == "permission_missing":
                        sm.mark_permission_missing(db, db.get(WmSync, self.client_id))
                    return
                if not sm.claim(db, self.client_id, at):
                    self.counts["sitemap_daily_limit"] += 1
                    return
            self._submit(found, why, listed)

    def _blocked(self, db: Session) -> str | None:
        """Почему сейчас нельзя писать в Вебмастер клиента (хвост счетчика sitemap_*); None: можно."""
        if service_hold.is_held(db, self.client_id):  # чтение разрешено и на легкой ступени, запись нет
            return "hold"
        if restore_guard.outbound_block(db) is not None:  # база из копии: доступ могли отозвать после нее
            return "restore_hold"
        self.token()
        conn = conns.get(db, self.client_id)
        # пока шел прогон, Яндекс отключили или подключили другой аккаунт: согласие там уже не к нашему токену
        if conn is None or conn.status != "active" or wq.generation(db, self.client_id) != self._issued:
            return "connection_changed"
        return None if sm.may_send(conn) else "permission_missing"

    def _known(self, url: str) -> tuple[bool, bool]:
        """(Вебмастер знает карту, оба списка прочитаны). Чтение списков в аккаунте клиента ничего не меняет.
        Сбой чтения списка не ответ «нет»: он виден счетчиком, карта отправляется как раньше.
        429 и отвергнутый токен останавливают клиента,
        состояние отправки и суточный предел при этом не трогаются: мы ничего не отправляли."""
        complete = True
        for tail, name in (("user-added-sitemaps", "added"), ("sitemaps", "found")):
            self.budget.check()
            try:
                if self.api.webmaster_sitemap_listed(self.token(), self.host_id, tail, url):
                    self.counts["sitemap_known_" + name] += 1
                    return True, True
            except ApiError as e:
                complete = False
                code = self._refusal(e)
                self.counts["sitemap_list_" + code] += 1
                self._reply("sitemap_list", e)
                if code == "rate_limited":
                    self._hold(e.retry_after)
                if code in ("rate_limited", "token_rejected"):
                    self._stop = code
                    raise Stop(self._stop) from None
        return False, complete

    @staticmethod
    def _refusal(e: ApiError) -> str:
        """Код сбоя. Яндекс ответил отказом: это не «не отвечает», и ждать его восстановления незачем."""
        if e.code == "unavailable" and e.status is not None and e.status < 500:
            return "error"
        return CODE_MAP.get(e.code, "error")

    def _submit(self, found: sm.Sitemap, why: str, listed: bool) -> None:
        status, wait = "ok", None
        try:
            self.api.webmaster_submit_sitemap(self.token(), self.host_id, found.url)
        except ApiError as e:
            status = self._refusal(e)
            wait = e.retry_after if e.code == "rate_limited" else None
            self._detail("sitemap_submit_" + status, e)
            self._reply("sitemap_submit", e)
        with self.factory() as db:
            sm.finish(db, self.client_id, status, found.digest, self.clock())
            db.commit()
        # robots и listed читает client_asks: просить ли клиента вписать карту в robots.txt
        self._journal("webmaster.sitemap_submit", {"result": status, "reason": why, "urls": found.count,
                                                   "robots": found.in_robots, "listed": False if listed else None,
                                                   "map": sm.map_key(self.host_id, found.url)},
                      found.digest[:12])
        self.counts["sitemap_submit_" + status] += 1
        if status == "rate_limited":
            self._hold(wait)
            self._stop = "rate_limited"
            raise Stop(self._stop)
        if status == "token_rejected":
            self._stop = "token_rejected"
            raise Stop(self._stop)

    def recrawl(self) -> None:
        """Попросить Яндекс обойти новые статьи и страницы после наших правок (webmaster_recrawl). Перед просьбой
        страницу читаем сами: закрытую, ненайденную или уехавшую роботу не показываем. Шаг необязательный: своя ошибка
        остальной прогон клиента не портит."""
        try:
            self._recrawl()
        except (Stop, ClientTimeout, ApiError, crypto.KeyUnavailable):
            raise
        except Exception as e:  # noqa: BLE001
            log.error("Вебмастер, просьба обойти страницу: ошибка %s", type(e).__name__)
            self.counts["recrawl_error"] += 1

    def _recrawl(self) -> None:
        from echo_api import page_check  # page_check -> webmaster_collect: импорт на месте, без цикла

        with self.lock("recrawl") as got:
            if not got:
                self.counts["busy"] += 1
                return
            with self.factory() as db:
                pages, left, refused = wr.wanted(db, self.client_id, self._yandex_host(), self.subject, self.clock())
                blocked = "refused_wait" if refused else self._blocked(db) if pages else None
            if blocked is not None:
                self.counts["recrawl_" + blocked] += 1
                return
            rules = None
            for page in pages[:wr.READS]:
                if left <= 0:
                    self.counts["recrawl_daily_limit"] += 1
                    return
                if self.budget.expired():  # не успели: остальное завтра, это не сбой прогона
                    self.counts["recrawl_timeout"] += 1
                    return
                if rules is None:
                    robots = self._open("%s://%s/robots.txt" % site_probe.parse_url(page.url)[:2])
                    if page_check.judge(page.url, robots) == page_check.DOWN:  # молчит весь сайт: попытку не тратим
                        self.counts["recrawl_site_down"] += 1
                        return
                    rules = page_check.rules_of(robots)
                if page_check.shut(rules, page.url, (page_check.YANDEX_BOT,)):
                    self._asked(page, "page_blocked")
                    continue
                code = page_check.judge(page.url, self._open(page.url))
                if code not in (page_check.FINE, page_check.UNKNOWN):  # не пустили нас: о роботе это не говорит
                    self._asked(page, "page_" + code)
                    continue
                with self.factory() as db:  # пока читали страницу, доступ могли отозвать: проверяем прямо перед записью
                    blocked = self._blocked(db)
                if blocked is not None:
                    self.counts["recrawl_" + blocked] += 1
                    return
                rest = self._ask(page)
                left = left - 1 if rest is None else min(left - 1, rest)

    def _open(self, url: str):
        try:
            fetch = self.fetch or sm.default_fetch(site_probe.parse_url(url)[1])
            return fetch(url, site_probe.LIMIT_PAGE)
        except site_probe.ProbeError as e:
            return e

    def _ask(self, page) -> int | None:
        """Одна просьба. Возвращает остаток дневного предела по ответу Яндекса; None: не назван."""
        try:
            got = self.api.webmaster_recrawl(self.token(), self.host_id, page.url)
        except ApiError as e:
            status = self._refusal(e)
            self._reply("recrawl", e)
            if status == "rate_limited":
                if e.error_code == "QUOTA_EXCEEDED":  # кончились просьбы на сегодня, остальные методы работают
                    self._asked(page, wr.QUOTA, 0)
                    return 0
                self._hold(e.retry_after)
            if status in ("rate_limited", "token_rejected"):
                self._stop = status
                raise Stop(status) from None
            result = status if status == "forbidden" or not e.error_code else e.error_code.lower()
            self._asked(page, result)
            return 0 if result in wr.NO_RIGHT or status == "yandex_unavailable" else None
        self._asked(page, "known" if got["already"] else "ok", got["left"])
        return got["left"]

    def _asked(self, page, result: str, left: int | None = None) -> None:
        detail = {"result": result[:40], "reason": page.why, "site": wr.site_key(self.subject)}
        self._journal(wr.ACTION, detail if left is None else detail | {"left": left}, page.key, self.clock())
        self.counts[("recrawl_" + result)[:40]] += 1

    def _reply(self, prefix: str, e: ApiError) -> None:
        """Чем ответил Яндекс на отправку или чтение списка карт: счетчики «<префикс>_http_<слово>» и
        «<префикс>_code_<код ошибки>», без значений и тел ответов. Нет статуса у unavailable: ответа не было
        (сеть, тайм-аут)."""
        if e.status is not None:
            word = HTTP_WORDS.get(e.status) or {3: "redirect", 5: "server"}.get(e.status // 100, "other")
            self.counts[prefix + "_http_" + word] += 1
        elif e.code == "unavailable":
            self.counts[prefix + "_no_answer"] += 1
        if e.error_code:
            self.counts[(prefix + "_code_" + e.error_code.lower())[:40]] += 1

    def waiting(self) -> bool:
        """Яндекс просил не обращаться (429) и срок не вышел: к нему по клиенту не ходим, даже с --force."""
        with self.factory() as db:
            until = db.scalar(select(WmSync.retry_after_at).where(WmSync.client_id == self.client_id))
        return until is not None and self.clock() < until

    def rights(self) -> bool:
        """Права на сайт Вебмастера подтверждены? Клиент выбрал сайт, но состояние в базе пусто или не «подтвержден»
        (его пишет только кнопка проверки в кабинете): читаем у Яндекса один раз за прогон (GET сайта, право
        webmaster:hostinfo, ничего не создает и не меняет в аккаунте клиента) и записываем в `site` только
        «подтвержден». «Не подтвержден» и «нет данных» в базу не пишутся: прежнее состояние остается, клиент
        пропускается, причина в счетчиках (rights_*). Решение 132."""
        with self.factory() as db:
            site = db.scalar(select(Site).where(Site.client_id == self.client_id,
                                                Site.webmaster_host_id == self.host_id, Site.url == self.site_url))
            if site is None:  # выбор сайта или адрес сменили после отбора клиентов
                self.counts["rights_site_changed"] += 1
                return False
            if site.wm_state == "VERIFIED":
                return True
        self.budget.check()
        started = self.clock()
        try:
            token = self.token()
        except ApiError as e:  # Яндекс не выдал токен: без записи попытки клиент завтра снова был бы первым
            self._rights_refused(RIGHTS_REFUSAL.get(e.code, "error"), started)
            raise
        try:
            verified = self.api.webmaster_host_verified(token, self.host_id)
        except ApiError as e:
            self.counts["rights_" + e.code] += 1
            self._detail("rights_" + e.code, e)
            self._forbidden = self._forbidden or e.code == "forbidden"
            self._rights_refused(RIGHTS_REFUSAL.get(e.code, "error"), started)
            if e.code == "rate_limited":
                self._hold(e.retry_after)
                self._stop = "rate_limited"
                raise Stop(self._stop) from None
            if e.code == "token_rejected":  # статус подключения решает ежедневная проверка (token_health)
                self._stop = "token_rejected"
                raise Stop(self._stop) from None
            return False
        if verified is None:
            self.counts["rights_unknown"] += 1
            self._rights_refused("bad_response", started)
            return False
        if not verified:
            self.counts["rights_not_verified"] += 1
            self._rights_refused("forbidden", started)
            return False
        with self.factory() as db:
            site = db.scalar(select(Site).where(Site.client_id == self.client_id,
                                                Site.webmaster_host_id == self.host_id, Site.url == self.site_url))
            if site is None or not wm.store(db, site, self.site_url, self.host_id, self.host_id,
                                            {"state": "VERIFIED", "method": site.wm_method, "uin": site.wm_uin,
                                             "fail_reason": None}):
                self.counts["rights_site_changed"] += 1  # сайт или выбор сменили, пока шел вызов: к новому не относится
                return False
        self.counts["rights_verified"] += 1
        return True

    def _rights_refused(self, code: str, started: datetime) -> None:
        """Прав на сайт нет или Яндекс не дал их проверить: числа не собираем, а отказ запоминаем кодом сбоя в строках
        трех источников (прежние числа и их дата остаются). Кабинет по этим строкам показывает «нужно подтвердить права»
        вместо «подключено» (site_health.webmaster_rights); новая проверка в кабинете или удачный сбор это снимают.
        Разовый сбой (лимит, токен, непонятный ответ, Яндекс молчит) ничего нового о правах не говорит: записываем
        попытку, чтобы клиент ушел в конец очереди (отбор идет по давности), а прежнюю причину отказа оставляем."""
        with self.factory() as db:
            site = db.scalar(select(Site).where(Site.client_id == self.client_id,
                                                Site.webmaster_host_id == self.host_id))
            before = sh.rights_refusals(db, site) if site is not None else {}
        for source in sh.WM_SOURCES:
            kept = before.get(source)
            # «прав нет» и «сайта нет» сменяет только такой же прямой ответ, «Яндекс не ответил» любой ответ о правах
            if kept is not None and code not in sh.RIGHTS_ANSWERS and (
                    kept in sh.RIGHTS_ANSWERS or code not in sh.RIGHTS_FAILURES):
                self._error(source, kept, started)
            else:
                self._error(source, code, started)

    def run(self) -> None:
        try:
            self.steps()
        except Stop as stop:
            self.counts["stopped_" + stop.why] += 1
        except ClientTimeout:  # время клиента вышло: остальное в следующем запуске, сообщение нам шлет token_health
            self.counts["client_timeout"] += 1
        except ApiError as e:  # токен не получен (Яндекс недоступен): отмечено у источников, дальше не идем
            self.counts["token_" + e.code] += 1
        if ar.yandex_enabled():
            self.close_yandex_spans()

    def steps(self) -> None:
        if self.waiting():
            self.counts["rate_limit_wait"] += 1
            return
        if self.rights():
            self.stored("indexing", self.indexing)
            self.stored("search", self.search)
            self.stored("diagnostics", self.diagnostics)
            if wd.enabled():  # флаг ECHO_WM_DETAILS (Issue #973), по умолчанию включен
                self.details()
            if ar.yandex_enabled():
                self.article_search()  # раньше запросов: дни старше двух недель Яндекс не отдает
            if wq.enabled():  # флаг ECHO_WM_QUERIES (Issue #679), с решения 958 включен по умолчанию
                self.queries()
            self.sitemap()  # запись в Вебмастер последней: чтение важнее
            self.recrawl()
        if self._forbidden:
            self.probe()

    def probe(self) -> None:
        """Проба методов чтения Вебмастера после отказа 403 в этом прогоне (решение 805, раздел (6); webmaster_probe):
        HTTP-статус, код ошибки Яндекса и имена полей тела ошибки по каждому методу идут в строку итога (p_*), чтобы
        отличить нехватку права у приложения от недоступности Яндекса без ручных шагов. На строки источников не влияет.
        429 и отвергнутый токен останавливают клиента, как у источников; вышло время клиента: проба обрывается, это не
        сбой прогона (probe_timeout)."""
        token = self.token()
        try:
            results = wp.probe(self.api, token, self.host_id, self.clock().date(), check=self.budget.check)
        except wp.Halt as halt:
            self._probed(halt.partial)
            if halt.why == "rate_limited":
                self._hold(halt.retry_after)
            self._stop = halt.why
            raise Stop(self._stop) from None
        except ClientTimeout as e:
            self._probed(getattr(e, "partial", []))
            self.counts["probe_timeout"] += 1
            return
        except ApiError as e:  # номер сайта не прошел проверку формы
            self.counts["probe_" + e.code] += 1
            return
        self._probed(results)

    def _probed(self, results) -> None:
        self.counts["probe_clients"] += 1
        for key, value in wp.counters(results).items():
            # предел и на объединение клиентов: новые коды и поля сверх MAX_KEYS отбрасываются, статус метода остается
            room = sum(k.startswith("p_") for k in self.counts) < wp.MAX_KEYS
            if key.endswith("_http") or key in self.counts or room:
                self.counts[key] = value  # статус это значение, не сумма (webmaster_probe.counters)


def eligible(db: Session, only_slug: str | None = None):
    """Клиенты с активным подключением и выбранным сайтом Вебмастера (то же имя, что у сайта клиента). Давно не
    собиравшиеся первыми. Подтвержденность прав здесь не смотрим: состояние в базе может быть пустым, пока клиент
    не нажал проверку, поэтому ее перед сбором читает сам прогон клиента (ClientRun.rights, решение 132)."""
    query = (
        select(Client.id, Site.webmaster_host_id, Site.url, Site)
        .join(Site, Site.client_id == Client.id)
        .join(Connection, (Connection.client_id == Client.id) & (Connection.provider == conns.PROVIDER))
        .outerjoin(SiteMetric, (SiteMetric.client_id == Client.id) & (SiteMetric.source == "indexing"))
        .where(Connection.status == "active", Site.webmaster_host_id.is_not(None))
        .order_by(SiteMetric.attempted_at.asc().nulls_first(), Client.created_at)
    )
    if only_slug:
        query = query.where(Client.slug == only_slug)
    out = []
    for client_id, host_id, url, site in db.execute(query):
        if wm.origin_of(host_id) and wm.host_matches(site):  # чужой сайт Вебмастера за сайт клиента не выдаем
            out.append((client_id, host_id, url))
    return out


def skipped(db: Session, only_slug: str | None = None) -> Counter:
    """Сколько клиентов с сайтом не попали в отбор и почему: только закрытые коды и числа, без клиентов и адресов
    (строка «итог» идет в журнал службы, а `echo-ctl token-health-run` печатает ее в публичный журнал Actions).
    skip_no_connection: у клиента нет активного подключения Яндекса; skip_no_host: сайт Вебмастера не выбран;
    skip_host_mismatch: выбранный сайт Вебмастера не тот, что адрес сайта клиента."""
    query = (
        select(Client.id, Site.webmaster_host_id, Site, Connection.status)
        .join(Site, Site.client_id == Client.id)
        .outerjoin(Connection, (Connection.client_id == Client.id) & (Connection.provider == conns.PROVIDER))
    )
    if only_slug:
        query = query.where(Client.slug == only_slug)
    out = Counter()
    for _, host_id, site, status in db.execute(query):
        if status != "active":
            out["skip_no_connection"] += 1
        elif host_id is None:
            out["skip_no_host"] += 1
        elif not (wm.origin_of(host_id) and wm.host_matches(site)):
            out["skip_host_mismatch"] += 1
    return out


def run(factory, gateway, api, fetch=None, clock=None, only_slug=None, force=False,
        deadline: float | None = None, hard_stop: float | None = None) -> Counter:
    """Один прогон по клиентам. factory: sessionmaker. Возвращает счетчики итогов (без данных клиентов).

    deadline: момент time.monotonic(), после которого новых клиентов не начинаем (запуск из token_health делит один
    срок службы с проверкой токенов и другими сборщиками); без него RUN_DEADLINE от начала прогона.
    hard_stop: момент time.monotonic(), позже которого клиент не делает новых вызовов (жесткий срок службы): у каждого
    клиента свой предел CLIENT_LIMIT, ограниченный сверху hard_stop (Issue #523, collect_budget)."""
    clock = clock or (lambda: datetime.now(UTC))
    counts = Counter()
    with factory() as db:
        todo = eligible(db, only_slug)
        counts.update(skipped(db, only_slug))
    started = time.monotonic()
    stop_at = deadline if deadline is not None else started + RUN_DEADLINE
    where = {client_id: (host_id, url) for client_id, host_id, url in todo}

    def collect(client_id) -> None:
        if service_hold.held_in(factory, client_id, service_hold.FULL):  # полная ступень остановки (#627): сбора нет
            counts["service_hold"] += 1
            return
        budget = Budget(CLIENT_LIMIT, hard_stop)
        ClientRun(factory, gateway, api, fetch, client_id, *where[client_id], clock, counts, force, budget).run()
        counts["clients"] += 1

    each_client(list(where), stop_at, counts, collect, log, "Вебмастер, клиент %(client)s: ошибка %(error)s",
                "Ключ шифрования токенов недоступен (TOKEN_ENC_KEY): сбор остановлен", (gateway, api), factory=factory)
    return counts


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m echo_api.webmaster_collect")
    parser.add_argument("--client", help="slug клиента (по умолчанию все подходящие)")
    parser.add_argument("--force", action="store_true", help="не соблюдать паузу между прогонами источника")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    from echo_api.database import session_factory
    from echo_api.gateway import YandexGateway
    from echo_api.yandex_api import YandexApi

    try:
        counts = run(session_factory(), YandexGateway(), YandexApi(), only_slug=args.client, force=args.force)
    except Exception as e:  # noqa: BLE001 - база недоступна и т. п.: без этого прогон падал бы молча
        log.error("Сбор Вебмастера упал: %s", type(e).__name__)
        return 1
    print("итог: " + (", ".join("%s=%d" % kv for kv in sorted(counts.items())) or "клиентов нет"))
    return 1 if failed(counts) else 0


def failed(counts: Counter) -> bool:
    """Сбой у нас или прогон не дошел до всех клиентов (429, отказ Яндекса и «нужно действие» сбоем не считаются).
    Клиент, не уложившийся в свой предел времени, тоже сбой прогона: у него есть недособранное (Issue #523). Сбой
    записи снимка wm_snapshot (details_store_error) тоже: иначе снимок молча переставал бы обновляться."""
    return bool(counts["key_unavailable"] or counts["error"] or counts["client_failed"]
                or counts["not_collected"] or counts["client_timeout"]
                or counts["details_store_error"])  # снимок Вебмастера не записался: это наш сбой (приемка PR 1043)


if __name__ == "__main__":
    sys.exit(main())
