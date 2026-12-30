"""Первый сбор чисел сразу после подключения источника (решение 840, docs/decisions/840.md).

Зачем: числа «Здоровья сайта» и «Аналитики» собирает суточная служба echo-token-health (06:30 МСК). Клиент, который
подключил Метрику, Вебмастер или Search Console днем, видел «чисел пока нет» до следующего утра. Теперь сервер сам
собирает этого клиента в фоне через несколько секунд после подключения, теми же сборщиками, что суточный прогон.

Когда ставится (только владелец клиента, только при изменении):
- выбран новый или другой счетчик Метрики, новый или другой сайт Вебмастера (`PUT /api/site`);
- выбран новый или другой сайт Search Console или ресурс GA4 (`PUT /api/site/google`);
- права на сайт Вебмастера подтверждены, а Яндекс отдал сводку или данных о сайте у него еще нет (`pending`)
  (`POST /api/site/webmaster/check`, `/add`, `/verify`). Повтор «Проверить права», пока данных все нет, сбор не
  ставит (`waiting`);
- Яндекс или Google подключен или переподключен (возврат OAuth): собирается то, что уже выбрано.

Что делает задание клиента (по порядку, каждый шаг своим try, сбой одного не отменяет остальных):
0) оперативные числа последних 7 дней (`fresh_numbers.collect_client`, решение 937): Метрика, Search Console с
   неокончательными данными, GA4; так сегодняшние визиты видны сразу, хотя окно для анализа кончается раньше;
1) Метрика: `metrika_collect.collect_client` (итоги окна и разрезы по источникам визитов);
2) Вебмастер: `webmaster_collect.ClientRun` (права, индексация, поиск, диагностика) без шага карты сайта
   (карту с сайта клиента читает и отправляет в Вебмастер только суточный сбор);
3) Google: `google_metrics.collect_one` (Search Console и GA4 с согласия);
4) числа по дням за 180 дней (`metric_days.collect_client`): динамика и периоды 28/90 сразу, а не через сутки.

Пределы (не усилитель запросов, AGENTS.md):
- один поток на процесс (служба API одна), очередь не длиннее MAX_PENDING клиентов, повторная постановка клиента,
  который уже ждет, только добавляет источники;
- у каждого сборщика свой предел CLIENT_LIMIT (решение 124), у задания общий JOB_LIMIT;
- ставит задание только изменение (новый объект, подтвержденные права, новое подключение), а не повтор того же:
  каждое такое изменение само уже прошло через Яндекс или Google (сверка счетчика, проверка прав, согласие OAuth);
  «Проверить права» не ставит сбор, если сводку того же сайта меньше RECENT_OK назад уже пробовали и с тех пор ничего
  не изменилось (`tried`);
- источник, у которого тот же объект собран удачно меньше RECENT_OK назад, не собирается повторно;
- блокировки и паузы сборщиков действуют как в суточном прогоне (блокировка источника Метрики, пауза после 429
  Вебмастера, блокировка клиента у чисел по дням), полная остановка клиента (service_hold) тоже. Прогон
  Вебмастера идет с force: снимает MIN_GAP 6 часов (решение 117) у индексации, поиска и диагностики, а паузы
  популярных запросов и подробностей только после их сбоя; после удачного чтения эти паузы и пауза поиска по адресам
  статей (решение 154) действуют, пауза после 429 остается. Задание ставит изменение, которое могло прежний отказ
  устранить (права подтверждены, Яндекс переподключен), а частоту держат правило «только изменение» и RECENT_OK.
Задание, потерянное при перезапуске службы, не восстанавливается: числа соберет суточный прогон, как раньше.

Выключатель: ECHO_FIRST_COLLECT=off (по умолчанию включено), тогда числа только из суточного прогона.
В журнал службы идут только счетчики исходов и id клиента, без чисел и токенов (решение 110)."""
import logging
import os
import sys
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from echo_api import crypto, fresh_numbers, google_metrics, metric_days, metrika_collect, service_hold
from echo_api import google_oauth as go
from echo_api import site_health as sh
from echo_api import webmaster_collect as wc
from echo_api.collect_budget import CLIENT_LIMIT, Budget
from echo_api.models import Client, Site, SiteMetric, WmQuery, WmSnapshot

log = logging.getLogger("echo_api.first_collect")

ORDER = ("metrika", "webmaster", "google")
YANDEX = ("metrika", "webmaster")
GOOGLE = ("google",)
# ключи site_metric, которые пишет сборщик: по ним видно «уже собрано» и что показывать «собираем»
KEYS = {"metrika": ("goals",), "webmaster": ("indexing", "search", "diagnostics"), "google": sh.GOOGLE_KEYS}
JOB_LIMIT = 12 * 60  # секунд на задание клиента целиком: три сборщика по CLIENT_LIMIT и числа по дням не дольше
RECENT_OK = timedelta(minutes=30)  # тот же объект собран удачно недавно: повторно не собираем
WORKERS = 1
MAX_PENDING = 50  # клиентов в очереди процесса; дальше постановка отказывает (числа соберет суточный прогон)


def enabled() -> bool:
    return os.getenv("ECHO_FIRST_COLLECT", "on").strip().lower() != "off"


class Deps:
    """Сеть задания: шлюзы и клиенты API Яндекса и Google, фабрика сессий. В тестах подменяется."""

    @staticmethod
    def factory():
        from echo_api.database import session_factory

        return session_factory()

    @staticmethod
    def yandex():
        from echo_api.gateway import YandexGateway
        from echo_api.yandex_api import YandexApi

        return YandexGateway(), YandexApi()

    @staticmethod
    def google():
        """None: ключей приложения Google на сервере нет (выключатель google_oauth.configured)."""
        if not go.configured():
            return None
        from echo_api.google_api import GoogleApi

        return go.GoogleGateway(), GoogleApi()


class Runner:
    """Поток заданий процесса: WORKERS одновременно, остальные ждут."""

    def __init__(self, workers: int = WORKERS):
        self._pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="first-collect")

    def submit(self, fn) -> None:
        self._pool.submit(fn)


class InlineRunner:
    """Для тестов: выполняет сразу, в том же потоке."""

    def submit(self, fn) -> None:
        fn()


_runner = Runner()
_deps = Deps()
_lock = threading.Lock()
_pending: dict = {}  # client_id -> set(источников), ждут потока
_running: dict = {}  # client_id -> set(источников), собираются сейчас


def get_runner():
    return _runner


def get_deps():
    return _deps


def collecting_keys(client_id) -> frozenset:
    """Ключи site_metric, которые у клиента собираются первым сбором прямо сейчас или ждут потока: кабинет пишет
    «собираем первые числа» вместо «чисел пока нет». Только этот процесс (служба API одна)."""
    with _lock:
        names = _pending.get(client_id, set()) | _running.get(client_id, set())
    return frozenset(k for name in names for k in KEYS[name])


def schedule(client_id, sources, runner=None, deps=None) -> bool:
    """Поставить первый сбор источников клиента. Ничего не ждет и не бросает: сбой постановки сохранение не ломает,
    числа тогда соберет суточный прогон. True: задание поставлено или источники добавлены к ждущему."""
    wanted = {s for s in sources if s in ORDER}
    if not wanted or not enabled():
        return False
    with _lock:
        if client_id in _pending:
            _pending[client_id] |= wanted
            return True
        if len(_pending) >= MAX_PENDING:
            log.warning("первый сбор: очередь полна (%d), клиент %s ждет суточного прогона", MAX_PENDING, client_id)
            return False
        _pending[client_id] = wanted
    try:
        (runner or _runner).submit(lambda: _work(client_id, deps or _deps))
    except Exception as e:  # noqa: BLE001 - поток остановлен (выключение службы): числа соберет суточный прогон
        with _lock:
            _pending.pop(client_id, None)
        log.warning("первый сбор клиента %s не поставлен (%s)", client_id, type(e).__name__)
        return False
    return True


def _recent(factory, client_id, keys) -> bool:
    """У всех выбранных объектов этих ключей удачный сбор был меньше RECENT_OK назад: повторять не нужно. Ничего не
    выбрано: тоже True (собирать нечего, сборщик ответил бы «нет объекта»). Сбой не в счет: изменение, поставившее
    задание (права, переподключение), могло его устранить."""
    with factory() as db:
        fresh = _fresh(db, client_id, keys)
        db.rollback()
    return fresh


def _fresh(db, client_id, keys) -> bool:
    moment = datetime.now(UTC)
    site = db.scalar(select(Site).where(Site.client_id == client_id))
    if site is None:
        return True
    rows = {r.source: r for r in db.scalars(select(SiteMetric).where(SiteMetric.client_id == client_id,
                                                                     SiteMetric.source.in_(keys)))}
    for key in keys:
        subject, row = sh.subject_of(key, site), rows.get(key)
        if subject is None:
            continue
        if row is None or row.subject != subject or row.status != "ok" \
                or row.attempted_at is None or moment - row.attempted_at >= RECENT_OK:
            return False
    return True


def tried(db, client_id, read: str) -> bool:
    """Для кнопки «Проверить права» (read: ok или pending, что она сейчас прочитала): нужен ли еще один сбор Вебмастера.
    Нет, если он уже ждет, идет и сводку еще не записал, либо сводку того же сайта меньше RECENT_OK назад пробовали и с
    тех пор ничего не изменилось: она записана удачно, не записалась из-за нашего сбоя или срока, а при pending и
    «данных еще нет». Записанную сводку идущего задания судим по ее сайту и коду: его шаг Вебмастера мог уже получить
    отказ, а само задание еще читает Google и числа по дням. Иначе показатель, который падает стабильно, заставлял бы
    каждое нажатие читать все заново (#844). Любой другой сбой сводки (права, связь, токен, лимит) не в счет: кнопка
    только что прочитала ее, значит это прошло."""
    with _lock:
        waits, runs = "webmaster" in _pending.get(client_id, ()), "webmaster" in _running.get(client_id, ())
    if waits:
        return True
    calm = {"timeout", "error"} | (sh.WM_NOT_READY if read == "pending" else set())
    site = db.scalar(select(Site).where(Site.client_id == client_id))
    row = db.get(SiteMetric, (client_id, "indexing"))
    if row is None:
        return runs
    return (site is not None and row.subject == sh.subject_of("indexing", site)
            and (row.status == "ok" or row.error in calm)
            and row.attempted_at is not None and datetime.now(UTC) - row.attempted_at < RECENT_OK)


def _work(client_id, deps) -> None:
    with _lock:
        names = _pending.pop(client_id, set())
        _running[client_id] = set(names)
    try:
        counts = run_client(client_id, names, deps)
        log.info("первый сбор клиента %s: %s", client_id,
                 ", ".join("%s=%d" % kv for kv in sorted(counts.items())) or "нечего собирать")
    except Exception as e:  # noqa: BLE001 - поток не должен умирать: следующий клиент соберется
        log.error("первый сбор клиента %s упал (%s)", client_id, type(e).__name__)
    finally:
        with _lock:
            _running.pop(client_id, None)


def run_client(client_id, names, deps, clock=time.monotonic) -> Counter:
    """Задание одного клиента. Возвращает счетчики исходов без данных клиента."""
    counts = Counter()
    factory = deps.factory()
    hard_stop = clock() + JOB_LIMIT
    if service_hold.held_in(factory, client_id, service_hold.FULL):  # полная остановка (#627): сбора нет
        counts["service_hold"] += 1
        return counts
    yandex = deps.yandex() if any(n in YANDEX for n in names) else None
    google = deps.google() if "google" in names else None
    # оперативные числа первыми (решение 937): сегодняшние визиты и показы видны через секунды, даже когда окно чисел
    # для анализа (оно кончается за несколько дней до сегодня) еще пустое
    if clock() < hard_stop and fresh_numbers.enabled():
        try:
            counts.update(fresh_numbers.collect_safely(factory, client_id, yandex, google,
                                                       Budget(CLIENT_LIMIT, hard_stop, clock=clock)))
        except crypto.KeyUnavailable:
            counts["key_unavailable"] += 1
            log.error("первый сбор: ключ шифрования токенов недоступен (TOKEN_ENC_KEY)")
            return counts
    for name in ORDER:
        if name not in names:
            continue
        if clock() >= hard_stop:
            counts[name + "_not_started"] += 1
            continue
        if name == "google" and google is None:
            counts["google_not_configured"] += 1
            continue
        try:
            if _recent(factory, client_id, KEYS[name]):
                counts[name + "_recent"] += 1
                continue
            budget = Budget(CLIENT_LIMIT, hard_stop, clock=clock)
            if name == "metrika":
                counts["metrika_" + metrika_collect.collect_client(factory, *yandex, client_id, budget)] += 1
            elif name == "webmaster":
                counts.update(_webmaster(factory, yandex, client_id, budget))
            else:
                got = google_metrics.collect_one(factory, client_id, *google, budget=budget)
                counts.update({"google_" + k: v for k, v in got.items()})
        except crypto.KeyUnavailable:
            counts["key_unavailable"] += 1
            log.error("первый сбор: ключ шифрования токенов недоступен (TOKEN_ENC_KEY)")
            return counts
        except Exception as e:  # noqa: BLE001 - один источник не отменяет остальные
            counts[name + "_error"] += 1
            log.error("первый сбор клиента %s, %s: ошибка %s", client_id, name, type(e).__name__)
        finally:
            if yandex is not None:
                getattr(yandex[1], "forget_tokens", lambda: None)()
    counts.update(_days(factory, client_id, yandex, google, hard_stop, clock))
    return counts


class FirstWebmasterRun(wc.ClientRun):
    """Прогон Вебмастера первого сбора: тот же ClientRun, но без карты сайта и просьб обойти страницу. Сайт клиента
    читает только суточный сбор (отправка карты здесь запрещена решением 838): для первых чисел это не нужно.
    Дорогие чтения (популярные запросы, подробности, поиск по адресам статей) после удачного чтения держат свои паузы и
    здесь, иначе каждое повторное задание тратило бы квоту клиента (#844). После сбоя запросов и подробностей force их
    паузу по-прежнему снимает: изменение, поставившее задание, могло причину устранить."""

    def sitemap(self) -> None:
        self.counts["sitemap_later"] += 1

    def recrawl(self) -> None:  # тоже чтение сайта клиента и запись в Вебмастер: только суточный сбор (Issue #2053)
        self.counts["recrawl_later"] += 1

    def _paced(self, failed: bool, step, *args) -> None:
        force, self.force = self.force, self.force and failed
        try:
            step(*args)
        finally:
            self.force = force

    def queries(self) -> None:
        with self.factory() as db:
            row = db.get(WmQuery, self.client_id)
            failed = row is not None and row.status == "error"
        self._paced(failed, super().queries)

    def article_search(self) -> None:
        self._paced(False, super().article_search)  # пауза считается только от удачного чтения

    def _detail_kind(self, kind: str, read) -> None:
        with self.factory() as db:
            status = db.scalar(select(WmSnapshot.status).where(WmSnapshot.client_id == self.client_id,
                                                               WmSnapshot.kind == kind))
        self._paced(status == "error", super()._detail_kind, kind, read)


def _webmaster(factory, yandex, client_id, budget: Budget) -> Counter:
    counts = Counter()
    with factory() as db:
        slug = db.scalar(select(Client.slug).where(Client.id == client_id))
        todo = [row for row in wc.eligible(db, slug) if row[0] == client_id] if slug else []
        db.rollback()
    if not todo:
        counts["webmaster_not_eligible"] += 1  # нет активного Яндекса, сайт не выбран или другого имени
        return counts
    _, host_id, url = todo[0]
    inner = Counter()
    FirstWebmasterRun(factory, yandex[0], yandex[1], None, client_id, host_id, url, lambda: datetime.now(UTC), inner,
                      True, budget).run()
    counts.update({"webmaster_" + k: v for k, v in inner.items()})
    return counts


def _days(factory, client_id, yandex, google, hard_stop: float, clock) -> Counter:
    """Числа по дням (динамика, периоды 28/90, «с начала»): после сборщиков, в остаток срока задания."""
    if yandex is None and google is None:
        return Counter()
    if clock() >= hard_stop:
        return Counter(days_not_started=1)
    try:
        got = metric_days.collect_client(factory, client_id, yandex, google, Budget(CLIENT_LIMIT, hard_stop,
                                                                                   clock=clock))
    except crypto.KeyUnavailable:
        log.error("первый сбор: ключ шифрования токенов недоступен, числа по дням не читались")
        return Counter(key_unavailable=1)
    except Exception as e:  # noqa: BLE001
        log.error("первый сбор клиента %s, числа по дням: ошибка %s", client_id, type(e).__name__)
        return Counter(days_error=1)
    finally:
        if yandex is not None:
            getattr(yandex[1], "forget_tokens", lambda: None)()
    return Counter({"days_" + k: v for k, v in got.items()})


def safely(client_id, sources, runner=None, deps=None) -> None:
    """Для маршрутов: постановка после фиксации сохранения, любой сбой только в журнал."""
    try:
        schedule(client_id, sources, runner, deps)
    except Exception:  # noqa: BLE001 - сохранение важнее первого сбора
        log.warning("первый сбор не поставлен (%s)", type(sys.exc_info()[1]).__name__)
