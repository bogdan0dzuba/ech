"""Чтение статей читателями: недельные агрегаты контентной аналитики Яндекс Метрики по вышедшим статьям клиента
(Issue #858, перечень цикла улучшения статей #856, исследование 18.12.2026 `docs/research/article-pilot-20261218/`,
ветка chatgpt/article-pilot-20261218, раздел 4). Серверная часть: сбор, хранение, API карточки статьи. Экран этого
блока (ReaderBehavior) отдельной задачей.

Что измеряется (только штатными средствами счетчика клиента, без своего кода в браузере, платных сервисов и новых
прав; данных посетителей нет, только суммы по статье и неделе):
- V, S, R: просмотры материала, просмотры с прокруткой до конца, просмотры с дочтением (алгоритм Метрики);
- сумма секунд активности (складывается по неделям); «секунд активности на просмотр» это наш собственный показатель
  сумма / V, не среднее Метрики (его делителя справка не раскрывает), и подписывается так;
- посетители материала и перешедшие к другому материалу (переходы между материалами): по неделям НЕ складываются,
  показываются только по неделе.

Отдельно от входов из поиска и заявок: их считает article_contribution (#604): визиты людей из поиска, начавшиеся на
странице статьи, и достижения отмеченных клиентом целей в них. В ответе карточки они в отдельном блоке `goals` со
своим определением; чтение и заявки в одну величину не смешиваются, срабатывания целей не называются заявками.

Правила (AGENTS.md, «Честность»; источник только Яндекс, решение 110 для Google здесь не затрагивается):
- неделя понедельник-воскресенье (даты по календарю счетчика, часовой пояс счетчика хранится в строке недели); в базе
  только закрытые недели (воскресенье не позже «сегодня минус LAG_DAYS»), текущая и последняя неполная неделя не
  читаются и не выдаются за полные;
- нет строки статьи в полном отчете недели это НЕ ноль: «Метрика этой статьи за неделю не показала» (not_in_report);
  если отчет недели вообще без строк, это «нет данных чтения» (no_rows: контентная аналитика не включена, нет разметки
  или просмотров не было), а не «чтение нулевое»; хранятся все строки, которые Метрика показала
  (в том числе с нулями), недостающих строк мы не выдумываем;
- отчет принимается полным (accuracy=full, без выборки, адреса не повторяются, не больше MAX_REPORT_PAGES страниц),
  иначе ошибка без частичных чисел; строка с R > S или S > V хранится как есть и показывается «числа не сходятся» без
  долей (числа не исправляем);
- отказ по времени или по переходам не ломает остальное: каждая группа показателей читается своим отчетом, состояние
  группы (`time_state`, `recirc_state`) хранится в строке недели, неудавшаяся группа это «нет данных»;
- серия измерения = (разметка границы статьи, часовой пояс): смена версии разметки или пояса начинает новую серию,
  суммы и доли одной серией, данные разных серий не смешиваются (ECHO_MARKUP_DEPLOYED: решение 868 доставлено на
  сервер 18.12.2026; неделя выката `mixed` не входит ни в одну серию); статьи вне нашего блога (`external`: разметка
  страницы не наша, ее смену мы не видим) образуют свою серию;
- граница текста статьи в разметке по `url`/`@id` это гипотеза исследования, подтверждается в отладчике Метрики на
  разрешенном блоге (#857): пока BOUNDARY_CONFIRMED выключено, ответ несет `boundary_confirmed: false`, доли чтения не
  используются для решений;
- доли только из целых чисел; при основании меньше MIN_BASE доля не показывается (`small_base`), числа остаются;
  округление отображения до 0,1 пункта по правилу «половина вверх»;
- клиенты изолированы по client_id; адреса сопоставляются с публикацией общим ключом article_contribution.url_key;
  данные пишутся под блокировкой подключения (подключение отозвано или сменился счетчик: не пишем); стираются при
  отключении Яндекса и по правилам удаления клиента; значения в журнал не пишутся, только коды и счетчики.
Запуск: из token_health (полоса статей, общий бюджет клиента, решение 124) и отдельно
`python -m echo_api.article_reading`."""
import logging
import sys
import time
from collections import Counter
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from types import SimpleNamespace

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from echo_api import article_contribution as ac
from echo_api import article_results, counter_reading, crypto, lead_goals, service_hold, site_probe
from echo_api import connections as conns
from echo_api import yandex_api as ya
from echo_api import yandex_oauth as y
from echo_api.collect_budget import CLIENT_LIMIT, Budget, ClientTimeout
from echo_api.collect_run import each_client
from echo_api.models import (
    Article,
    ArticleReadingPage,
    ArticleReadingWeek,
    ArticleWindow,
    ArticleWindowPage,
    ClientBlog,
    Publication,
    Site,
    now,
)

log = logging.getLogger("echo_api.article_reading")

LAG_DAYS = ac.LAG_DAYS  # неделя закрыта, когда ее воскресенье не позже «сегодня минус 3 дня» (как числа дня)
HISTORY_WEEKS = 12  # глубина чтения закрытых недель
MAX_WEEKS_PER_RUN = 4  # недель одного клиента за запуск (новые первыми): квоты Метрики, остальное завтра
MAX_FAILS_PER_RUN = 3  # неудавшихся недель одного клиента за запуск: систематический отказ не гоняем по всем неделям
MIN_GAP = ac.MIN_GAP  # после сбоя неделя не перечитывается раньше
RETRY_DAYS = 14  # группы показателей (время, переходы), не прочитанные из-за временного отказа, дочитываются так долго
MIN_BASE = 30  # доля не показывается при основании меньше (просмотров; для дочтений среди долиставших: доскроллов)
MAX_LIST = article_results.MAX_PAGES  # статей в списке чтения (новые первыми)
RUN_DEADLINE = 10 * 60
ORIGIN = "Яндекс Метрика"
# решение 868 доставлено на сервер 18.12.2026 09:31 UTC (первый выкат с коммитом 646fdb5): граница серий разметки блога
ECHO_MARKUP_DEPLOYED = date(2026, 12, 18)
BOUNDARY_CONFIRMED = False  # привязка Метрики к блоку echo_article по url/@id еще не подтверждена в отладчике (#857)
TRANSIENT = frozenset({"rate_limited", "quota_exceeded", "unavailable", "timeout"})
# группа с отказом перечитывается RETRY_DAYS: имя показателя могли исправить
RETRY_STATES = TRANSIENT | {"bad_response"}
GLOBAL = frozenset({"rate_limited", "quota_exceeded", "token_rejected"})  # общий для клиента отказ: стоп
CORE = ("ym:s:publisherviews", "ym:s:publisherViewsFullScroll", "ym:s:publisherViewsFullRead")
TIME = ("ym:s:publisherviews", "ym:s:sumPublisherArticleInvolvedTimeSeconds")
RECIRC = ("ym:s:publisherviews", "ym:s:publisherusers", "ym:s:publisherArticleUsersRecircled")
CONTENT_OFF = "content_off"  # счетчик не отдает контентную аналитику: настройка счетчика, не сбой (Issue #2193)
CONTENT_WAIT = "content_wait"  # настройка верная, но Метрика чтение еще не отдает: первых просмотров не было
PROBLEM = frozenset({"not_collected", "error", "no_rows", "inconsistent", "markup_changed", "shared_address"})


class NotFound(LookupError):
    """Публикации нет у этого клиента (чужая или несуществующая): маршрут отвечает 404."""


class ReadingError(ValueError):
    """Неверный запрос чтения: маршрут отвечает 422."""


# ---------- недели, серии, доли ----------

def week_monday(day: date) -> date:
    return day - timedelta(days=day.weekday())


def closed_weeks(today: date, count: int = HISTORY_WEEKS) -> list[date]:
    """Понедельники закрытых недель, старые первыми: воскресенье недели не позже «сегодня минус LAG_DAYS»."""
    last = today - timedelta(days=LAG_DAYS)
    newest = week_monday(last)
    if newest + timedelta(days=6) > last:
        newest -= timedelta(days=7)
    return [newest - timedelta(days=7 * n) for n in range(count - 1, -1, -1)]


def markup_of(hosted: bool, week_start: date) -> str:
    """Серия разметки границы статьи недели: echo_v1 (до выката 868), echo_v2 (после), mixed (неделя выката), external
    (страница не нашего блога: разметка не наша, ее смену не видно)."""
    if not hosted:
        return "external"
    if week_start + timedelta(days=6) < ECHO_MARKUP_DEPLOYED:
        return "echo_v1"
    if week_start > ECHO_MARKUP_DEPLOYED:
        return "echo_v2"
    return "mixed"


def hosted_hosts(db: Session, client_id) -> frozenset:
    """Имена сайтов, которые отдает наш шаблон блога: свой статический сайт и подтвержденный включенный блог клиента на
    поддомене (решение 90); у WordPress, Тильды и сайта клиента разметка не наша."""
    own = {ya.host_of(h) for h in site_probe.OWN_STATIC_SITES}
    blog = db.scalar(select(ClientBlog).where(ClientBlog.client_id == client_id, ClientBlog.enabled.is_(True),
                                              ClientBlog.verified_at.is_not(None)))
    return frozenset(own | ({ya.host_of(blog.host)} if blog is not None else set()))


def percent(part: int, whole: int) -> float:
    """Процент из целых чисел, округление до 0,1 пункта по правилу «половина вверх» (выбор Echo: внутреннего
    округления Метрики справка не раскрывает)."""
    return float((Decimal(part) * 100 / Decimal(whole)).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))


def _fmt(value: float) -> str:
    text = "%d" % value if value == int(value) else "%.1f" % value
    return text.replace(".", ",")


def _share(key: str, part, whole, text: str, basis: str) -> dict:
    out = {"key": key, "percent": None, "label": None, "basis": basis, "base": whole, "reason": None}
    if part is None or whole is None:
        out["reason"] = "no_data"
    elif whole == 0:
        out["reason"] = "zero"
    elif whole < MIN_BASE:
        out["reason"] = "small_base"
    else:
        value = percent(part, whole)
        out["percent"], out["label"] = value, text % _fmt(value)
    return out


def shares(views, scroll, read, seconds) -> dict:
    """Доли чтения с подписью основания. Каждая: {"percent", "label", "basis", "base", "reason"}; percent None, если
    делитель неизвестен, равен нулю или меньше MIN_BASE (reason: no_data, zero, small_base). Пример: 100 просмотров,
    40 доскроллов, 20 дочтений: 40% от всех просмотров, 50% из долиставших и 20% от всех просмотров."""
    out = {
        "scrolled_of_views": _share("scrolled_of_views", scroll, views, "Долистали до конца %s%% от всех просмотров",
                                    "от всех просмотров"),
        "read_of_scrolled": _share("read_of_scrolled", read, scroll, "Дочитали %s%% из долиставших до конца",
                                   "из долиставших до конца"),
        "read_of_views": _share("read_of_views", read, views, "Дочитали %s%% от всех просмотров",
                                "от всех просмотров"),
    }
    value, reason = None, None
    if seconds is None or views is None:
        reason = "no_data"
    elif views == 0:
        reason = "zero"
    elif views < MIN_BASE:
        reason = "small_base"
    else:
        value = round(seconds / views, 1)
    out["seconds_per_view"] = {
        "key": "seconds_per_view", "value": value, "base": views, "reason": reason,
        "label": None if value is None else "%s с активности на просмотр" % _fmt(value),
        "basis": "сумма секунд активности, деленная на число просмотров; это не среднее время Метрики"}
    return out


def recirculation(users, moved) -> dict:
    """Доля посетителей статьи, перешедших к другому материалу: по одной неделе, по неделям не складывается."""
    return _share("recirculated_of_users", moved, users, "Перешли к другим материалам %s%% читателей статьи",
                  "от посетителей этой статьи за неделю")


# ---------- чтение сервиса ----------

def _read_host(api, token, counter: int, metrics: tuple, first: date, last: date, host: str, budget: Budget) -> dict:
    """Все строки отчета по одному имени сайта (страницы по METRIKA_LANDING_LIMIT): {адрес: [числа]}. Отчет принимается
    только полным (без выборки, адреса не повторяются, не больше MAX_REPORT_PAGES страниц)."""
    out, offset, page = {}, 1, 0
    while True:
        page += 1
        if page > ac.MAX_REPORT_PAGES:
            raise ac.ReportError("too_many_rows")
        budget.check()
        got = api.metrika_reading(token, counter, metrics, first, last, host, offset=offset)
        if got["sampled"]:
            raise ac.ReportError("sampled")  # выборку за точные числа не выдаем
        for url, values in got["rows"]:
            if url is None:
                continue  # адрес не пришел: строку не к чему отнести
            if url in out:
                raise ac.ReportError("bad_response", "repeat_page")  # повтор на другой странице: выдача сдвинулась
            out[url] = values
        offset += len(got["rows"])
        # при округленном total_rows идем до неполной страницы: по округленному числу конец не определить
        if (not got["rows"] or len(got["rows"]) < ya.METRIKA_LANDING_LIMIT
                or (not got["rounded"] and offset > got["total_rows"])):
            return out


def _ints(values) -> list:
    """Целые числа строки отчета. Пустое значение (null) не ноль: отчет с ним не принимается (у группы это отказ
    группы, у основного отчета ошибка недели)."""
    out = []
    for v in values:
        if v is None:
            raise ac.ReportError("bad_response", "empty_number")
        if isinstance(v, float):
            if v != int(v):
                raise ac.ReportError("bad_response", "fraction")
            v = int(v)
        out.append(v)
    return out


def _by_key(rows: dict, keys: dict) -> tuple[dict, Counter, int]:
    """Строки отчета по нашим статьям: ({публикация: [числа]}, {публикация: строк}, чужих строк). Строки одной статьи с
    разными адресами (с якорем и без, http и https) складываются; число строк нужно, чтобы не складывать посетителей
    (уникальных по строке)."""
    out, count, foreign = {}, Counter(), 0
    for url, values in rows.items():
        pid = keys.get(ac.url_key(url))
        if pid is None:
            foreign += 1
            continue
        count[pid] += 1
        values = _ints(values)
        have = out.get(pid)
        out[pid] = values if have is None else [a + b for a, b in zip(have, values)]
    return out, count, foreign


def _apply_time(out: dict, extra: dict, count: Counter) -> None:
    for pid, values in extra.items():
        if pid not in out or values[0] != out[pid]["views"]:
            raise ac.ReportError("bad_response", "time_views")  # просмотры разошлись: секунды к статье не относим
        out[pid]["seconds"] = values[1]
    if any(out[pid]["views"] and pid not in extra for pid in out):
        raise ac.ReportError("bad_response", "time_missing")  # статья с просмотрами без времени: отчет неполный


def _apply_recirc(out: dict, extra: dict, count: Counter) -> None:
    for pid, values in extra.items():
        if pid not in out or values[0] != out[pid]["views"]:
            raise ac.ReportError("bad_response", "recirc_views")
        if count[pid] > 1:
            continue  # уникальные посетители двух адресов одной статьи не складываются: нет данных
        users, moved = values[1], values[2]
        if moved > users:
            raise ac.ReportError("bad_response", "recirc_users")
        out[pid]["users"], out[pid]["recirculated"] = users, moved


def fetch_week(api, token: str, counter: int, pages: list, first: date, last: date, budget: Budget) -> dict:
    """Одна неделя: основной отчет (V, S, R) и две дополнительные группы своими отчетами. {"rows": число строк отчета
    по всем материалам сайтов, "pages": {публикация: {...}}, "time_state", "recirc_state", "foreign", "why": причины
    отказа групп из закрытого набора}. Сбой основного отчета это ошибка недели; сбой группы дает
    только ее состояние (числа группы нет). Общий отказ (токен, лимит) поднимается."""
    keys = ac.by_key(pages)
    found = {h for h in (ya.host_of(u) for _, u, _ in pages) if h and ya.METRIKA_READING_HOST_RE.fullmatch(h)}
    # фильтр «адрес содержит имя» у example.ru уже отдает и blog.example.ru: имя, покрытое другим, отдельно не читаем
    hosts = sorted(h for h in found if not any(h.endswith("." + o) for o in found))
    if not hosts:
        raise ac.ReportError("bad_response", "no_host")

    def report(metrics):
        rows = {}
        for host in hosts:
            for url, values in _read_host(api, token, counter, metrics, first, last, host, budget).items():
                if url in rows:
                    raise ac.ReportError("bad_response", "repeat_host")  # адрес пришел по двум именам сайта
                rows[url] = values
        return rows

    core_rows = report(CORE)
    core, _, foreign = _by_key(core_rows, keys)
    out = {pid: {"views": v[0], "scroll": v[1], "read": v[2], "seconds": None, "users": None, "recirculated": None}
           for pid, v in core.items()}
    states, why = {"time_state": "ok", "recirc_state": "ok"}, []
    for name, metrics, apply in (("time_state", TIME, _apply_time), ("recirc_state", RECIRC, _apply_recirc)):
        try:
            extra, count, _ = _by_key(report(metrics), keys)
            apply(out, extra, count)
        except (ya.ApiError, ac.ReportError) as e:
            code = ac._code(e)
            if code in GLOBAL:
                raise
            states[name] = code
            why += [e.detail] if code == "bad_response" and e.detail else []
            for item in out.values():  # группа не принята целиком: ее чисел нет ни у одной статьи
                if name == "time_state":
                    item["seconds"] = None
                else:
                    item["users"] = item["recirculated"] = None
    return {"rows": len(core_rows), "pages": out, "foreign": foreign, "why": why, **states}


# ---------- запись ----------

def _row(db: Session, client_id, week: date) -> ArticleReadingWeek | None:
    return db.get(ArticleReadingWeek, (client_id, week), populate_existing=True)


def _still_same(db: Session, client_id, subject: str) -> bool:
    """Перед записью: подключение не отозвано и счетчик тот же (строка подключения блокируется до конца транзакции)."""
    conn = conns.get(db, client_id, lock=True)
    if conn is None or conn.status != "active":
        db.rollback()
        return False
    site = db.scalar(select(Site).where(Site.client_id == client_id).execution_options(populate_existing=True))
    if site is None or str(site.metrika_counter_id or "") != subject:
        db.rollback()
        return False
    return True


def _drop_other_subject(db: Session, client_id, subject: str) -> None:
    """Недели другого счетчика к этому сайту не относятся: стираются (строки статей уходят каскадом)."""
    db.execute(delete(ArticleReadingWeek).where(ArticleReadingWeek.client_id == client_id,
                                                ArticleReadingWeek.subject != subject[:300]))


def save(db: Session, client_id, week: date, subject: str, pages: list, hosted: frozenset, got: dict, settings: dict,
         started: datetime) -> None:
    """Заменить снимок недели целиком. Транзакцию не фиксирует."""
    _drop_other_subject(db, client_id, subject)
    row = _row(db, client_id, week)
    if row is None:
        row = ArticleReadingWeek(client_id=client_id, week_start=week)
        db.add(row)
    row.subject, row.status, row.error, row.attempted_at, row.fetched_at = subject[:300], "ok", None, started, now()
    row.tz, row.publisher = settings.get("tz"), settings.get("publisher")
    row.rows_total, row.articles, row.pages_fp = got["rows"], len(pages), ac.fingerprint(pages)
    row.time_state, row.recirc_state = got["time_state"], got["recirc_state"]
    db.flush()
    db.execute(delete(ArticleReadingPage).where(ArticleReadingPage.client_id == client_id,
                                                ArticleReadingPage.week_start == week))
    known = {pid: url for pid, url, _ in pages}
    for pid, item in got["pages"].items():
        if pid not in known:
            continue
        db.add(ArticleReadingPage(client_id=client_id, week_start=week, publication_id=pid,
                                  markup=markup_of(ya.host_of(known[pid]) in hosted, week),
                                  views=item["views"], full_scroll=item["scroll"], full_read=item["read"],
                                  seconds=item["seconds"], users=item["users"], recirculated=item["recirculated"]))


def record_failure(db: Session, client_id, week: date, subject: str, code: str, started: datetime) -> None:
    """Последняя попытка не удалась: код в строку, прежний снимок недели остается. Транзакцию не фиксирует."""
    _drop_other_subject(db, client_id, subject)
    row = _row(db, client_id, week)
    if row is None:
        row = ArticleReadingWeek(client_id=client_id, week_start=week)
        db.add(row)
    row.subject, row.status, row.error, row.attempted_at = subject[:300], "error", code, started


# ---------- сбор ----------

_DUE_FIELDS = ("error", "status", "subject", "attempted_at", "fetched_at", "pages_fp", "time_state", "recirc_state",
               "rows_total")


def due(row, subject: str, pages: list, at: datetime) -> bool:
    """Пора ли читать неделю: снимка нет, сменились счетчик или набор статей, или группа показателей не прочитана из-за
    временного отказа (в пределах RETRY_DAYS). После недавней попытки (MIN_GAP) не читаем, кроме двух случаев: наша
    ошибка (сервис ни при чем) и предел Метрики (его паузу ведет очередь сборщика)."""
    if row is None or row.subject != subject[:300]:
        return True  # другой счетчик читается сразу: прежние недели к нему не относятся
    if at - row.attempted_at < MIN_GAP and row.error not in ("error", "rate_limited"):
        return False
    if row.fetched_at is None:
        return True
    if row.pages_fp != ac.fingerprint(pages):
        return True
    if (at - row.fetched_at).days < RETRY_DAYS:
        return _public(row.time_state) in RETRY_STATES or _public(row.recirc_state) in RETRY_STATES
    return False


def _is_retry(row, subject: str, pages: list) -> bool:
    """Неделя уже прочитана этим счетчиком и тем же набором статей; пора ее только ради повтора группы показателей."""
    return (row is not None and row.subject == subject[:300] and row.fetched_at is not None
            and row.pages_fp == ac.fingerprint(pages))


def _plan(db: Session, client_id) -> str | None:
    """Номер счетчика, если его можно читать (подключение Яндекса активно): то же правило, что у сборщиков."""
    site = db.scalar(select(Site).where(Site.client_id == client_id))
    conn = conns.get(db, client_id)
    if site is None or conn is None or conn.status != "active" or not site.metrika_counter_id:
        return None
    return str(site.metrika_counter_id)


def _token(factory, client_id, gateway, box: dict, budget: Budget) -> str:
    if "token" in box:
        return box["token"]
    budget.check()  # обновление токена это тоже вызов наружу
    with factory() as db:
        conn = conns.get(db, client_id)
        if conn is None or conn.status != "active":
            raise y.OAuthError("подключение не активно")
        try:
            box["token"] = conns.access(db, conn, gateway)[0]
        finally:
            db.rollback()
    return box["token"]


def _settings(api, token: str, subject: str) -> dict:
    """Часовой пояс и признак «контентная аналитика включена» счетчика. Сбой этого вызова чтению не мешает: поля
    «не известно» (None), а не «выключено»; общий отказ (токен, лимит) поднимается."""
    try:
        return api.metrika_counter_settings(token, int(subject))
    except ya.ApiError as e:
        if ac._code(e) in GLOBAL:
            raise
        return {"tz": None, "publisher": None}


def _content_off(api, token: str, subject: str, e: Exception, rows: dict, first: date, last: date,
                 budget: Budget) -> bool:
    """Отказ на запрос (400) потому, что счетчик не отдает контентную аналитику, а не из-за нашего запроса. Только у
    счетчика, который еще ни разу не читался: если раньше числа приходили, это отказ, и о нем надо сообщить."""
    if (ac._code(e), getattr(e, "detail", None)) != ("bad_response", "http_bad_request"):
        return False
    if any(r.subject == subject and r.fetched_at is not None for r in rows.values()):
        return False
    budget.check()
    try:
        return not api.metrika_reading_on(token, int(subject), first, last)
    except ya.ApiError:
        return False  # не узнали: остается обычный отказ


def _public(code: str | None) -> str | None:
    return code.partition(":")[0] if code else code


def _streak(previous, started: datetime, field: str, code: str) -> str:
    """Серия по счетчику и группе, не по неделе отчета. Внутренний суффикс не попадает в ответ."""
    if code not in ("bad_response", "http_bad_request") or previous is None:
        return code
    prior = getattr(previous, field)
    if _public(prior) not in ("bad_response", "http_bad_request") or (field != "error" and previous.error):
        return code
    gap = (started.astimezone(UTC).date() - previous.attempted_at.astimezone(UTC).date()).days
    if gap not in (0, 1):
        return code
    days = {"2": 2, "3": 3}.get(prior.partition(":")[2], 1) + gap
    return code if days == 1 else f"{code}:{min(days, 3)}"


def _tune(factory, client_id, api, token: str, subject: str, url: str, hosted, budget: Budget, fetch) -> str:
    """Проверить и, если можно, исправить настройку счетчика (`counter_reading`). Сбой этого шага чтению не мешает:
    отказ доступа и предел Метрики тут же встретит само чтение."""
    try:
        return counter_reading.ensure(factory, client_id, api, token, subject, url, hosted, budget, fetch)
    except ya.ApiError as e:
        return "failed_" + ac._code(e)


def collect_client(factory, client_id, yandex, budget: Budget, today: date | None = None, fetch=None) -> Counter:
    """Один клиент: каждая неделя своим try. Счетчики исходов без данных клиента."""
    counts = Counter()
    today = today or now().date()
    if service_hold.held_in(factory, client_id, service_hold.FULL):  # полная остановка (#627): как у сборщиков
        counts["service_hold"] += 1
        return counts
    with factory() as db:
        subject = _plan(db, client_id)
        pages = article_results.site_pages(db, client_id, limit=None)
        hosted = hosted_hosts(db, client_id)
        rows = {r.week_start: SimpleNamespace(**{k: getattr(r, k) for k in _DUE_FIELDS})
                for r in db.scalars(select(ArticleReadingWeek).where(ArticleReadingWeek.client_id == client_id))}
        db.rollback()
    if subject is None or not pages:
        counts["nothing_to_do"] += 1
        return counts
    if yandex is None:
        counts["skipped"] += 1
        return counts
    previous = max((r for r in rows.values() if r.subject == subject), key=lambda r: r.attempted_at, default=None)
    gateway, api = yandex
    box, settings, done, fails = {}, None, 0, 0
    first_reads, retries = [], []
    setting = "read" if any(r.subject == subject and r.rows_total for r in rows.values()) else None
    for week in reversed(closed_weeks(today)):  # новые первыми
        last = week + timedelta(days=6)
        win = ac.pages_in(pages, last)
        if not win:
            counts["no_articles"] += 1
            continue
        if not due(rows.get(week), subject, win, now()):
            counts["fresh"] += 1
            continue
        # повтор группы с отказом идет после первых чтений: иначе постоянный отказ группы у новых недель съедал бы
        # весь лимит запуска каждый день, а старые недели не читались бы никогда (Н9)
        (retries if _is_retry(rows.get(week), subject, win) else first_reads).append((week, last, win))
    for week, last, win in first_reads + retries:
        if done >= MAX_WEEKS_PER_RUN:
            counts["deferred"] += 1
            continue
        if budget.expired():
            counts["client_timeout"] += 1
            return counts
        started = now()
        try:
            token = _token(factory, client_id, gateway, box, budget)
            if setting is None:  # счетчик еще не показал ни одной строки чтения
                setting = _tune(factory, client_id, api, token, subject, pages[0][1], hosted, budget, fetch)
                counts["setting_" + setting] += 1
            if settings is None:
                budget.check()
                settings = _settings(api, token, subject)
            got = fetch_week(api, token, int(subject), win, week, last, budget)
        except ClientTimeout:
            counts["client_timeout"] += 1
            return counts
        except (ya.ApiError, ac.ReportError) as e:
            try:
                off = _content_off(api, box.get("token", ""), subject, e, rows, week, last, budget)
            except ClientTimeout:
                counts["client_timeout"] += 1
                return counts
            if off:  # настройка счетчика, не сбой: остальные недели ответят так же, завтра спросим снова
                counts["content_off"] += 1
                ready = setting in counter_reading.READY
                _failure(factory, client_id, week, subject, CONTENT_WAIT if ready else CONTENT_OFF, started)
                break
            code = ac._code(e)
            counts["error" if code == "error" else "failed_" + code] += 1
            if code == "bad_response" and e.detail:  # почему не принят: слово из закрытого набора, только буквы
                counts["why_" + e.detail] += 1
            stored = _streak(previous, started, "error", code)
            if _failure(factory, client_id, week, subject, stored, started):
                previous = SimpleNamespace(error=stored, attempted_at=started, time_state=None, recirc_state=None)
                counts.pop("reading_rejected", None)
                if stored.endswith(":3"):
                    counts["reading_rejected"] = 1
            fails += 1
            if code in GLOBAL or fails >= MAX_FAILS_PER_RUN:
                break  # общий для клиента отказ или повтор отказа: остальные недели не читаем
            continue
        except crypto.KeyUnavailable:
            raise
        except (y.OAuthError, conns.TemporaryError, crypto.CryptoError) as e:
            counts["skipped_" + type(e).__name__] += 1
            break
        except Exception as e:  # noqa: BLE001 - одна неделя не отменяет остальные; значения не пишем
            log.error("чтение статей: неделя упала (%s)", type(e).__name__)
            counts["error"] += 1
            previous = None
            _failure(factory, client_id, week, subject, "error", started)
            fails += 1
            if fails >= MAX_FAILS_PER_RUN:
                break
            continue
        done += 1
        with factory() as db:
            if not _still_same(db, client_id, subject):
                counts["skipped"] += 1
                break
            states = {field: _streak(previous, started, field, got[field]) for field in ("time_state", "recirc_state")}
            save(db, client_id, week, subject, win, hosted, {**got, **states}, settings, started)
            db.commit()
            counts["ok"] += 1
        previous = SimpleNamespace(error=None, attempted_at=started, **states)
        counts.pop("reading_rejected", None)
        if any(value.endswith(":3") for value in states.values()):
            counts["reading_rejected"] = 1
        for name in ("time_state", "recirc_state"):
            if got[name] != "ok":
                counts["group_" + got[name]] += 1
        for why in got["why"]:
            counts["why_" + why] += 1
    return counts


def _failure(factory, client_id, week, subject, code, started) -> bool:
    try:
        with factory() as db:
            if not _still_same(db, client_id, subject):
                return False
            record_failure(db, client_id, week, subject, code, started)
            db.commit()
            return True
    except Exception as e:  # noqa: BLE001 - отметка сбоя не записалась: завтра попытка снова
        log.warning("чтение статей: отметка сбоя не записана (%s)", type(e).__name__)
        return False


def run(factory, yandex=None, deadline: float | None = None, hard_stop: float | None = None) -> Counter:
    """Один прогон по клиентам. yandex: пара (gateway, api) или None (сервис не настроен)."""
    counts = Counter()
    ids = ac.due_clients(factory)
    stop_at = deadline if deadline is not None else time.monotonic() + RUN_DEADLINE

    def collect(client_id) -> None:
        counts.update(collect_client(factory, client_id, yandex, Budget(CLIENT_LIMIT, hard_stop)))

    each_client(ids, stop_at, counts, collect, log, "чтение статей: клиент упал (%(error)s)",
                "ключ шифрования токенов недоступен: чтение статей не читалось", yandex,
                factory=factory, only_metrika=True)
    return counts


def failed(counts: Counter) -> bool:
    """Сбой ключа, наша ошибка, три дня отказов Метрики подряд или запись, задевшая чужие настройки счетчика."""
    names = (*("setting_" + word for word in counter_reading.ALARM),
             "reading_rejected", "key_unavailable", "client_failed", "error")
    return any(counts[name] for name in names)


# ---------- ответ кабинета ----------

def _state(row, page, counter: str, shared: bool = False) -> str:
    """Состояние недели для статьи: ok, not_in_report (в отчете недели статьи нет), shared_address (адрес у другой
    публикации, числа недели у нее), no_rows (отчет недели без единой строки), not_collected, error, inconsistent (R > S
    или S > V), markup_changed (неделя выката разметки)."""
    if row is None or row.fetched_at is None or row.subject != counter:
        return "error" if row is not None and row.status == "error" and row.subject == counter else "not_collected"
    if page is not None:
        if page.markup == "mixed":
            return "markup_changed"
        return "ok" if 0 <= page.full_read <= page.full_scroll <= page.views else "inconsistent"
    if row.rows_total == 0:
        return "no_rows"
    return "shared_address" if shared else "not_in_report"


def _week_item(week: date, published: date, row, page, counter: str, hosted: bool, shared: bool = False) -> dict:
    state = _state(row, page, counter, shared)
    live = row is not None and row.fetched_at is not None and row.subject == counter
    item = {"week_start": week.isoformat(), "week_end": (week + timedelta(days=6)).isoformat(), "state": state,
            "first_week": published > week, "markup": page.markup if page is not None else markup_of(hosted, week),
            "tz": row.tz if live else None, "error": _public(row.error) if state == "error" else None,
            "views": None, "full_scroll": None, "full_read": None, "seconds": None, "users": None,
            "recirculated": None, "time_state": _public(row.time_state) if live else None,
            "recirc_state": _public(row.recirc_state) if live else None, "shares": None, "recirculation": None}
    if state in ("ok", "inconsistent"):
        item.update(views=page.views, full_scroll=page.full_scroll, full_read=page.full_read, seconds=page.seconds,
                    users=page.users, recirculated=page.recirculated)
    if state == "ok":
        item["shares"] = shares(page.views, page.full_scroll, page.full_read, page.seconds)
        item["recirculation"] = recirculation(page.users, page.recirculated)
    return item


def _series_key(item: dict) -> tuple:
    return item["markup"], item["tz"]


def window(items: list) -> dict:
    """Суммы и доли за недели ОДНОЙ серии (серия последней недели с данными): числа разных серий не смешиваются, недели
    других серий только перечислены в `other_series`. Посетители и переходы по неделям не складываются (они только в
    `items`)."""
    ok = [i for i in items if i["state"] == "ok"]
    out = {"series": None, "weeks_total": len(items), "weeks_with_data": 0, "weeks_without_rows": 0,
           "complete": False, "views": None, "full_scroll": None, "full_read": None, "seconds": None, "shares": None,
           "other_series": []}
    if not ok:
        return out
    current = _series_key(ok[-1])
    same = [i for i in ok if _series_key(i) == current]
    silent = [i for i in items if i["state"] == "not_in_report" and _series_key(i) == current]
    other = Counter(_series_key(i) for i in ok if _series_key(i) != current)
    views = sum(i["views"] for i in same)
    scroll = sum(i["full_scroll"] for i in same)
    read = sum(i["full_read"] for i in same)
    seconds = sum(i["seconds"] for i in same) if all(i["seconds"] is not None for i in same) else None
    out.update(series={"markup": current[0], "tz": current[1], "from": same[0]["week_start"],
                       "to": same[-1]["week_end"]},
               other_series=[{"markup": m, "tz": tz, "weeks": n} for (m, tz), n in sorted(other.items(), key=str)],
               weeks_with_data=len(same), weeks_without_rows=len(silent), views=views, full_scroll=scroll,
               full_read=read, seconds=seconds, shares=shares(views, scroll, read, seconds))
    out["complete"] = not other and not any(i["state"] in PROBLEM for i in items)
    return out


def _gate(site: Site | None, yconn) -> str | None:
    if yconn is None or yconn.status == "revoked":
        return "not_connected"
    if site is None or not site.metrika_counter_id:
        return "no_counter"
    return ac._metrika_gate(site, yconn)


def _published(pub_at) -> date | None:
    return None if pub_at is None else article_results._published_day(pub_at)


def _weeks_for(published: date, today: date, count: int) -> list[date]:
    first = week_monday(published)
    return [w for w in closed_weeks(today, count) if w >= first]


def _load(db: Session, client_id, weeks: list, pids=None) -> tuple[dict, dict]:
    if not weeks:
        return {}, {}
    rows = {r.week_start: r for r in db.scalars(select(ArticleReadingWeek).where(
        ArticleReadingWeek.client_id == client_id, ArticleReadingWeek.week_start.in_(weeks)))}
    q = select(ArticleReadingPage).where(ArticleReadingPage.client_id == client_id,
                                         ArticleReadingPage.week_start.in_(weeks))
    if pids is not None:
        q = q.where(ArticleReadingPage.publication_id.in_(pids))
    return rows, {(p.week_start, p.publication_id): p for p in db.scalars(q)}


def _body(items: list, rows: dict, weeks: list, gate: str | None) -> dict:
    """status, reason и окно по неделям статьи."""
    body = {"status": "no_data", "reason": None, "window": window(items)}
    marks = [i["error"] for i in items if i["error"] in (CONTENT_OFF, CONTENT_WAIT)]
    if gate is not None:
        body["reason"] = gate
    elif not weeks:
        body["reason"] = "too_early"
    elif any(i["state"] in ("ok", "not_in_report") for i in items):
        body["status"] = "ok"
    elif marks:  # последняя проверка настройки вернее прежних недель
        body["reason"] = marks[-1]
    elif any(r.publisher is False for r in rows.values() if r.fetched_at is not None):
        body["reason"] = CONTENT_OFF
    elif any(i["state"] == "error" for i in items):
        body["reason"] = "error"
    elif any(i["state"] == "no_rows" for i in items):
        body["reason"] = "no_rows"
    elif any(i["state"] in ("inconsistent", "markup_changed", "shared_address") for i in items):
        body["reason"] = items[-1]["state"]
    else:
        body["reason"] = "not_collected_yet"
    return body


def goals(db: Session, client_id, pid, published: date, site: Site | None, pages_all: list) -> dict:
    """Входы из поиска и заявки через статью (#604): визиты людей из поиска, начавшиеся на странице этой статьи, и
    достижения выбранных клиентом целей в них, по периодам снимков article_window. Это не чтение статьи и не заявки,
    принятые бизнесом. Нет снимка = «нет данных»; статья в полном снимке без строки = ноль визитов (нет данных, если
    Метрика назвала не все страницы: unnamed), но не статья, чей
    адрес занят другой публикацией (shared_address): ее визиты посчитаны у той. pages_all: статьи, которые собирает
    снимок."""
    lead_ids = lead_goals.chosen(site) if site is not None else []
    leads_set = lead_goals.fingerprint(lead_ids) if lead_ids else None
    wins = {r.period: r for r in db.scalars(select(ArticleWindow).where(
        ArticleWindow.client_id == client_id, ArticleWindow.source == "metrika"))}
    pages = {p.period: p for p in db.scalars(select(ArticleWindowPage).where(
        ArticleWindowPage.client_id == client_id, ArticleWindowPage.source == "metrika",
        ArticleWindowPage.publication_id == pid))}
    counter = str(site.metrika_counter_id or "") if site is not None else ""
    periods = {}
    for period in ac.PERIODS:
        row = wins.get(period)
        item = {"status": "no_data", "reason": "not_collected_yet", "from": None, "to": None, "fetched_at": None,
                "visits": None, "leads": None, "leads_reason": None, "unnamed": None}
        if row is not None and row.fetched_at is not None and row.subject == counter:
            item.update({"from": row.day_from.isoformat(), "to": row.day_to.isoformat(),
                         "fetched_at": row.fetched_at.isoformat()})
            if published > row.day_to:
                item["reason"] = "not_yet_published"
            elif ac.shares_address(pages_all, pid, row.day_to):
                item["reason"] = "shared_address"
            elif period not in pages and all(p[0] != pid for p in pages_all):
                item["reason"] = "not_in_collection"  # дальше потолка статей снимка: ноль ей не приписываем
            else:
                page = pages.get(period)
                rest = ac.unnamed({"visits": row.site_visits_rest, "leads": row.site_leads_rest},
                                  {"visits": row.site_visits, "leads": row.site_leads})
                item.update(status="ok", reason=None)
                item["visits"] = ac.known(page.visits if page is not None else 0, rest["visits"])
                item["unnamed"] = rest  # type: ignore[assignment]
                if row.site_leads is None or row.leads_set != leads_set:
                    item["leads_reason"] = "not_chosen" if leads_set is None else "no_data"
                else:
                    item["leads"] = ac.known((page.leads or 0) if page is not None else 0, rest["leads"])
        periods[period] = item
    return {"source": ORIGIN, "kind": "search_visits_entering_article", "periods": periods,
            "definition": "Визиты людей из поиска, начавшиеся на странице этой статьи, и достижения выбранных вами "
                          "целей в этих визитах. Это не чтение статьи и не заявки, принятые бизнесом."}


def card(db: Session, client_id, publication_id, weeks: int = HISTORY_WEEKS, today: date | None = None) -> dict:
    """Ответ GET /api/site/articles/{id}/reading: поведение читателей одной статьи по закрытым неделям. Только чтение,
    сервисы не вызываются: недели пишет сборщик. NotFound: публикации нет у клиента; ReadingError: неверное число
    недель."""
    if isinstance(weeks, bool) or not isinstance(weeks, int) or not 1 <= weeks <= HISTORY_WEEKS:
        raise ReadingError("bad_weeks")
    today = today or now().date()
    got = db.execute(select(Publication, Article.title).join(Article, Article.id == Publication.article_id)
                     .where(Publication.id == publication_id, Publication.client_id == client_id,
                            Publication.channel == "site")).first()
    if got is None:
        raise NotFound("publication")
    pub, title = got
    site = db.scalar(select(Site).where(Site.client_id == client_id))
    published = _published(pub.published_at) if pub.status == "published" else None
    body = {"publication_id": str(pub.id), "title": title, "url": pub.url,
            "published_on": published.isoformat() if published else None, "source": ORIGIN,
            "boundary_confirmed": BOUNDARY_CONFIRMED, "status": "no_data", "reason": None, "weeks": [],
            "window": window([]), "goals": None, "min_base": MIN_BASE}
    if published is None or not pub.url:
        body["reason"] = "not_published"
        return body
    everything = article_results.site_pages(db, client_id, limit=None)
    # снимки вклада считают только MAX_PAGES новых статей (article_contribution)
    body["goals"] = goals(db, client_id, pub.id, published, site, everything[:article_results.MAX_PAGES])
    gate = _gate(site, conns.get(db, client_id))
    counter = str(site.metrika_counter_id or "") if site is not None else ""
    wks = _weeks_for(published, today, weeks)
    rows, pages = _load(db, client_id, wks, [pub.id])
    hosted = ya.host_of(pub.url) in hosted_hosts(db, client_id)
    items = [_week_item(w, published, rows.get(w), pages.get((w, pub.id)), counter, hosted,
                        ac.shares_address(everything, pub.id, w + timedelta(days=6))) for w in wks]
    body.update(_body(items, rows, wks, gate))
    body["weeks"] = items
    return body


def card_for_article(db: Session, client_id, article_id, weeks: int = HISTORY_WEEKS, today: date | None = None) -> dict:
    """То же чтение, но по статье (карточка кабинета знает article_id, а не publication_id): берется последняя вышедшая
    запись «сайт» этой статьи. Статья есть, а вышедшей записи нет: ответ «не вышла» без чисел. Статьи нет у клиента:
    NotFound (чужая и несуществующая неразличимы)."""
    if isinstance(weeks, bool) or not isinstance(weeks, int) or not 1 <= weeks <= HISTORY_WEEKS:
        raise ReadingError("bad_weeks")
    article = db.scalar(select(Article).where(Article.id == article_id, Article.client_id == client_id))
    if article is None:
        raise NotFound("article")
    pub = db.scalar(select(Publication).where(
        Publication.article_id == article.id, Publication.client_id == client_id, Publication.channel == "site",
        Publication.status == "published").order_by(Publication.published_at.desc().nulls_last(),
                                                     Publication.id).limit(1))
    if pub is None:
        return {"publication_id": None, "title": article.title, "url": None, "published_on": None, "source": ORIGIN,
                "boundary_confirmed": BOUNDARY_CONFIRMED, "status": "no_data", "reason": "not_published",
                "weeks": [], "window": window([]), "goals": None, "min_base": MIN_BASE}
    return card(db, client_id, pub.id, weeks, today)


def listing(db: Session, client_id, weeks: int = 4, today: date | None = None) -> dict:
    """Ответ GET /api/site/articles-reading: чтение вышедших статей за последние закрытые недели (одна серия на
    статью, без смешения), новые статьи первыми, до MAX_LIST. Только чтение."""
    if isinstance(weeks, bool) or not isinstance(weeks, int) or not 1 <= weeks <= HISTORY_WEEKS:
        raise ReadingError("bad_weeks")
    today = today or now().date()
    site = db.scalar(select(Site).where(Site.client_id == client_id))
    gate = _gate(site, conns.get(db, client_id))
    counter = str(site.metrika_counter_id or "") if site is not None else ""
    pages_list = article_results.site_pages(db, client_id, limit=MAX_LIST)
    wks = closed_weeks(today, weeks)
    rows, pages = _load(db, client_id, wks, [pid for pid, _, _ in pages_list])
    hosted_set = hosted_hosts(db, client_id)
    titles = dict(db.execute(select(Publication.id, Article.title).join(Article, Article.id == Publication.article_id)
                             .where(Publication.client_id == client_id,
                                    Publication.id.in_([pid for pid, _, _ in pages_list]))).all()) if pages_list else {}
    everything = article_results.site_pages(db, client_id, limit=None)
    shared = {w: ac.shared_addresses(everything, w + timedelta(days=6)) for w in wks}
    out = []
    for pid, url, published in pages_list:
        mine = [w for w in wks if w >= week_monday(published)]
        hosted = ya.host_of(url) in hosted_set
        items = [_week_item(w, published, rows.get(w), pages.get((w, pid)), counter, hosted,
                            pid in shared[w]) for w in mine]
        part = _body(items, rows, mine, gate)
        win = part["window"]
        out.append({"publication_id": str(pid), "title": titles.get(pid), "url": url,
                    "published_on": published.isoformat(), "status": part["status"], "reason": part["reason"],
                    "window": {k: win[k] for k in ("series", "weeks_total", "weeks_with_data", "weeks_without_rows",
                                                   "complete", "views", "full_scroll", "full_read", "seconds",
                                                   "shares")}})
    return {"source": ORIGIN, "boundary_confirmed": BOUNDARY_CONFIRMED, "weeks": [w.isoformat() for w in wks],
            "min_base": MIN_BASE, "items": out}


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    from echo_api.database import session_factory
    from echo_api.gateway import YandexGateway

    try:
        counts = run(session_factory(), (YandexGateway(), ya.YandexApi()))
    except Exception as e:  # noqa: BLE001 - база недоступна и т. п.
        log.error("чтение статей упало: %s", type(e).__name__)
        return 1
    print("итог чтения статей: " + (", ".join("%s=%d" % kv for kv in sorted(counts.items())) or "клиентов нет"))
    return 1 if failed(counts) else 0


if __name__ == "__main__":
    sys.exit(main())
