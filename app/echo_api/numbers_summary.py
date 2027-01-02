"""Сводка чисел клиентов без входа в кабинет (Issue #553, проверка шагов прогона #454).

`python -m echo_api.numbers_summary` (через `echo-ctl numbers`): для каждого клиента и источника чисел (Метрика,
Вебмастер, Search Console, GA4) печатает, есть ли числа, свежие ли они, когда была последняя попытка сбора и чем она
закончилась. Так координатор видит из облака, дошли ли данные до кабинета, не заходя в него.

Правила:
- только чтение: сессия базы переводится в режим READ ONLY до первого запроса, запись невозможна;
- статусы источников те же, что видит клиент: берутся из `site_health.build` (один источник правды: проверка прав,
  выбора сайта, подключения, свежести и подмены объекта измерения не дублируется), поверх них добавлены даты и итог
  последней попытки из `site_metric` и `wm_sync`;
- журналы GitHub Actions публичные (Issue #180): наружу идут только счетчики, даты, булевы признаки и короткие коды из
  закрытых списков. Значений метрик, адресов сайтов, логинов, имен, токенов и текстов ошибок нет (единственное
  исключение: пути страниц echo-ai.tech в строках `yandex page`, Issue #2006); клиент это порядковый
  номер по дате создания и признак «внутренний» (решение 99: Лида и Echo AI), распознаваемый по сайту в самом коде;
- вывод только ASCII (ops/echo-ctl сверяет это перед печатью в канал SSH);
- нет данных = «нет данных» (`status=no_data`, `значений=0/N`), в ноль это не превращается;
- предел вывода 1 МБ в `ops/echo-ctl` (около 800 клиентов при полном наборе источников, около 1,3 КБ на клиента):
  после него сводка отказывает целиком, а не обрезается;
- в `site_metric` хранится только последнее значение источника, поэтому «число точек за 30 дней» из задачи заменено
  числом непустых показателей последней записи и датой периода; история по дням теперь в `site_metric_history`
  (Issue #602): строки `days <источник>` дают итог периодов 28 и 90 дней, как его видит клиент в «Аналитике», и
  число несобранных дней (решение 805), без значений;
- строка `publish`: подключение автоматической публикации так, как его видит клиент (движок сайта, ответ «где выходят
  статьи», состояние, вид канала, причина, доступ к репозиторию, подтвержден ли формат статьи); только короткие коды,
  адресов нет;
- строка `search split` (Issue #2055): собраны ли переходы по названию компании, по системам и периодам: `ok` или
  код причины (`few_data`, `no_name`, `no_title`, `empty`), `-` еще не собирали; без значений;
- строки `fresh <источник>` (решение 937): оперативные числа последних 7 дней: статус, причина, дней с числами из 7,
  есть ли числа сегодня (yes/no), когда обновлено; без значений;
- строка `channels` (Issue #1131): каналы анонсов `tg` и `vk` как `подключение/анонсы` (`active/on`: разрешение на
  анонсы действует, `off`: переключатель выключен или сменился адрес сайта, `-` не подключен) и `merge`: сливаем ли
  PR статей сами (`auto`), это делает владелец сайта (`manual`) или репозитория нет (`-`);
- строка `members`: сколько людей в клиенте, владельцев, входов по почте и через Яндекс ID, сотрудников платформы
  (числа, без имен и адресов);
- строка `analysis` (решение 958): восемь этапов анализа бизнеса и сайта (`client_analysis.KEYS`) как
  `этап=состояние/причина`, только коды из закрытых списков, без чисел и адресов;
- строки `cycle`, `cycle articles`, `cycle pubs` и `cycle blocked` (поручение владельца 18.12, направление 6;
  `client_progress`, решение 950, полный перечень кодов в docs/decisions/950.md): ход работы от пакета до вышедших
  статей. В `cycle` коды шагов (остановка, пакет и источник потолка, бриф, страницы, набор тем, решения по темам,
  план, ymyl, передача в подготовку статей), в `cycle articles` и `cycle pubs` статьи и публикации канала site по
  статусам, в `cycle blocked` шаги, которые мешают дальше, и кто действует (client/team/system). Только коды и числа;
  строка длиннее предела ops/echo-ctl (300 знаков) заменяется на `too_long`, а не роняет сводку;
- строка `cycle auto` (Issue #625): выходят ли статьи внутреннего проекта без согласования (решения 1277 и 1364).
  `mode=on` или `off`, в `hold` причины через запятую: пауза, тариф, адрес и выключенный режим называются вместе,
  лимиты пакета только без них. `ready` статей система вправе принять, когда режим включен и `hold` пуст, `client`
  ждут человека. `new`: держит ли новые статьи запрет проверки страниц Google (docs/PAGE-WATCH.md, раздел 3): `auto`
  остановила система, `owner` владелец проекта, `go` не держит, `-` проверка страниц выключена. Остальные запреты
  публикатора (срез, восстановление базы, допуск, темп и дата выхода) здесь не видны.
  У клиента без отметки «Внутренний проект компании» всегда `external`: журнал запуска публичный, а режим выдал бы
  оплату. По той же причине `cycle articles` складывает принятое системой с ожидающим согласования, а
  `cycle blocked` у внешнего клиента называет `published` только при паузе, сбое и ожидании страницы или слияния;
- строка `brief` (Issue #625): было ли подтверждение облачного брифа и к какой версии оно относится. `approval=none`
  не подтверждали ни разу, `current` подтверждена нынешняя версия, `stale` подтверждали прежний текст; времена
  подтверждения, последней правки анкеты, выгрузки и согласования плана. Хешей и текста нет;
- строка `company` (Issue #1206): черновик «О компании» по сайту. `draft` это `company_profile_service.draft_state`
  (ready ждет подтверждения, gaps собран не весь, pending собирается, unread сайт не открылся, none собрать нечего),
  `missing` обязательные поля, которых нет ни на сайте, ни в ответах, `run` исход последнего изучения и код причины,
  `pages` и `facts` порядок чисел, `rules` версия правил, `opened` и `confirmed` открывал и подтверждал ли черновик
  человек, `site` код, почему последняя проверка сайта закончилась «нет данных» (`-` прошла). Значений полей нет;
- строка `baseline` (Issue #625): состояние исходного среза сайта (`site_baseline.list_states`). Нужен `sealed`: без
  него первая публикация на сайт не пойдет. `late` (первая публикация была раньше среза) выпуск не держит.
- строка `google data` (Issue #1508): как подключен Google (`via=link` по ссылке клиента, `cabinet` из кабинета, `none`
  подключения нет) и с какого времени (у подключенных до миграции 0117 это первое подключение), и сколько строк с
  данными Google лежит у проекта без действующего подключения: `strategies` версии стратегии с числами Google, `rows`
  строки остальных таблиц, которые стирает `connections.erase_google_data` (выбранный сайт и ресурс Google не в счет,
  они в строке клиента: `selected`). При действующем подключении обе `-`: сколько данных отдал Google, не печатаем
  (решение 110). `baseline` это записанные вручную до Issue #502 строки Google исходного среза, считаются у всех;
- строка `page watch`: проверка страниц в поиске. `state` on, off или `by_owner` (выключил человек), `run` и `status`
  время и исход последнего прохода с кодом причины; `check` и `check_why` то же у своей проверки страниц (page_check,
  Issue #1768). Открытые причины, по которым страниц нет в поиске (`search_problem`), только у своих проектов:
  `google` (yes или no), `yandex` и `site` (коды);
- строки `yandex pages` и `yandex page`: последнее событие каждой страницы в поиске Яндекса: `at` день события, `seen`
  последний заход робота, `counted` входит ли в причины `page watch`, `path` адрес без домена. Только у echo-ai.tech
  (`OPEN_SITE`): это наш публичный сайт, а в событиях только адреса, уже известные поиску. У остальных, и у Лиды тоже,
  адресов и дат нет;
- последняя строка `jobs` (Issue #1635): фоновые работы. `known` сколько работ отметились из скольких, `succeeded`
  сколько хоть раз получились, `failing` какие падают сейчас (`работа/ошибок подряд/класс ошибки`), `silent` какие
  обходы перестали отмечаться.
"""
import os
import re
import sys
from collections import Counter
from contextlib import nullcontext
from datetime import UTC, date, datetime, timedelta
from urllib.parse import urlsplit

from sqlalchemy import cast, func, literal, or_, select, text
from sqlalchemy.dialects.postgresql import JSONPATH
from sqlalchemy.orm import Session

from echo_api import (
    article_results,
    article_review,
    brief,
    client_analysis,
    company_profile_service,
    job_health,
    lead_goals,
    page_lift,
    page_watch,
    page_watch_gate,
    repo_access,
    search_problems,
    service_hold,
    webmaster_recrawl,
    work_access,
)
from echo_api import client_progress as progress
from echo_api import connections as conns
from echo_api import google_oauth as go
from echo_api import publish_connection as pc
from echo_api import service_activation as sa
from echo_api import service_package as spk
from echo_api import site_baseline as sb
from echo_api import site_health as sh
from echo_api import site_page_days as spd
from echo_api import site_pages as sp
from echo_api import site_plan_service as plan_svc
from echo_api import strategy as st
from echo_api import traffic_sources as ts
from echo_api import webmaster_sitemap as wms
from echo_api.database import get_engine
from echo_api.models import (
    AppUser,
    Article,
    ArticleDay,
    ArticleResult,
    ArticleWindow,
    Brief,
    Client,
    CompanyProfileDraft,
    Connection,
    GoogleSite,
    Membership,
    MonthlyReportPart,
    PageCheck,
    PageImprove,
    PageLift,
    PageTrial,
    PageWatch,
    PageWatchDay,
    PageWatchPage,
    SearchProblem,
    SearchSplit,
    Site,
    SiteBaselineItem,
    SiteMetric,
    SiteMetricHistory,
    SitePageWindow,
    SitePlan,
    SiteTrafficDay,
    SiteTrafficState,
    Strategy,
    TgChannel,
    ThreadsChannelAccess,
    VkChannelAccess,
    WeeklyReportPart,
    WeeklySignal,
    WmSnapshot,
    WmSync,
    now,
)
from echo_api.publishing import crosspost, service_publication
from echo_api.publishing.live import site_target

SCHEMA = 1
# внутренние клиенты по имени сайта (решение 99); имена сайта наружу не идут, только метка из этого списка
INTERNAL_SITES = {"lida-ai.ru": "lida", "echo-ai.tech": "echo-ai"}
OPEN_SITE = "echo-ai"  # наш публичный сайт: адреса его страниц, известные Яндексу, можно печатать в открытый журнал
YANDEX_PAGES = 60  # строк `yandex page`: сначала исключенные
# движки сайта, ответы «где выходят статьи» и доступы к репозиторию (закрытые списки: в вывод идут только они)
PUBLISH_ENGINES = frozenset({"wordpress", "tilda", "bitrix", "other", "unknown", "static"})
PUBLISH_PLACES = frozenset({"path", "subdomain", "none"})
PUBLISH_KINDS = frozenset({"wordpress", "repo", "tilda", "blog"})
REPO_METHODS = frozenset({"token", "app"})
# источники чисел по группам и ключи site_health, из которых они собираются
GROUPS = (
    ("metrika", ("goals",)),
    ("webmaster", ("indexing", "search", "diagnostics", "sitemap")),
    ("gsc", ("google_search", "google_genai")),
    ("ga4", ("google_traffic",)),
    ("pagespeed", ("speed",)),  # скорость сайта (Issue #38, решение 1016): ключ сервера, подключения клиента не нужно
)
STATUSES = frozenset({"ok", "stale", "no_data", "error", "action_required", "not_connected", "pending"})
CONN_STATUSES = frozenset({"active", "needs_action", "revoked"})
ANALYSIS_STATES = frozenset(client_analysis.STATES)
WM_STATES = frozenset({"NONE", "IN_PROGRESS", "VERIFIED", "VERIFICATION_FAILED", "INTERNAL_ERROR"})
# исходы проверки живости токена (token_health.Result.kind) и карты сайта: закрытые списки, остальное «other»
CHECK_RESULTS = frozenset({"ok", "expiring", "needs_action", "api_rejected", "refresh_lost", "unavailable",
                           "app_rejected", "app_unavailable", "unreadable", "error", "revoked", "skipped"})
SITEMAP_READ = frozenset({"ok", *wms.READ_FAILS})
SITEMAP_SENT = frozenset({"ok", "known", "unknown", "permission_missing", *sh.ERROR_CODES})
CONN_REASONS = frozenset({"scopes_missing", "refresh_rejected", "no_refresh_token", "api_rejected"})
_CODE = re.compile(r"[a-z][a-z0-9_]{0,40}")
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


def _code(value, allowed=None) -> str:
    """Короткий код из закрытого вида. Пусто = «-», любое другое значение (текст, кусок секрета) = «other»."""
    if value is None or value == "":
        return "-"
    if isinstance(value, str) and (value in allowed if allowed is not None else _CODE.fullmatch(value)):
        return value
    return "other"


def _yes(flag) -> str:
    return "yes" if flag else "no"


def _date(value) -> str:
    """Дата UTC (ГГГГ-ММ-ДД) из времени или строки ISO; нет значения = «-»."""
    if value is None:
        return "-"
    if isinstance(value, str):
        head = value[:10]
        return head if _DATE.fullmatch(head) else "other"
    return sh._aware(value).astimezone(UTC).strftime("%Y-%m-%d")


def _moment(value) -> str:
    """Время попытки с точностью до минуты, UTC; нет значения = «-»."""
    if value is None:
        return "-"
    return sh._aware(value).astimezone(UTC).strftime("%Y-%m-%dT%H:%MZ")


def _host(url: str | None) -> str:
    host = (url or "").strip().lower().split("://", 1)[-1].split("/", 1)[0].split(":", 1)[0]
    return host[4:] if host.startswith("www.") else host


def _connection(conn: Connection | None) -> dict:
    if conn is None:
        return {"status": "none", "reason": "-", "check": "-", "checked": "-"}
    return {"status": _code(conn.status, CONN_STATUSES), "reason": _code(conn.reason, CONN_REASONS),
            "check": _code(conn.check_result, CHECK_RESULTS), "checked": _date(conn.checked_at)}


def _sources_flags(db: Session, client_id, site: Site | None, row: SiteMetric | None) -> tuple[str, str, str]:
    """Признаки разреза по источнику визита (Issue #613) без значений, для живой сверки на счетчике Лиды:
    sources= ok (сумма визитов разреза за окно источника goals равна его визитам без роботов: группировки не теряют
    визитов), differ (не равна), nocmp (сравнить нечем: окно не собрано целиком или числа нет), error:<код>
    (последний сбор разреза не удался; код: подробность из traffic_sources.DETAILS, иначе код сбоя из ERROR_CODES),
    - (разрез не собирался для нынешнего счетчика); unknown= no, ids (пришли источники не из справочника), engines
    (переходы из поиска без ссылающегося домена), both; ai_ads= yes (были рекламные переходы с домена нейросети:
    ссылки ChatGPT с utm_source могут попадать в «Рекламу»), no, -."""
    state = db.get(SiteTrafficState, client_id)
    subject = sh.subject_of("goals", site) if site is not None else None
    if state is None or subject is None or state.subject != subject:
        return "-", "-", "-"
    unknown = {(False, False): "no", (True, False): "ids", (False, True): "engines", (True, True): "both"}[
        (state.unknown_sources > 0, state.unknown_engines > 0)]
    ai_ads = "yes" if state.ai_ads > 0 else "no"
    if state.status != "ok":
        # причина сбоя из закрытого списка (подробность, иначе основной код): без значений и текстов (Issue #759)
        code, detail = ts.unpack(state.error)
        return "error:" + (detail or code or "error"), unknown, ai_ads
    data = (row.data if row is not None and row.subject == subject else None) or {}
    humans = data.get("visits_no_robots") if isinstance(data, dict) else None
    if humans is None or row.period_from is None or row.period_to is None:
        return "nocmp", unknown, ai_ads
    first, last = row.period_from.astimezone(sh.MSK).date(), row.period_to.astimezone(sh.MSK).date()
    days = db.execute(select(func.count(), func.coalesce(func.sum(SiteTrafficDay.visits), 0)).where(
        SiteTrafficDay.client_id == client_id, SiteTrafficDay.subject == subject, SiteTrafficDay.bucket == "total",
        SiteTrafficDay.day >= first, SiteTrafficDay.day <= last)).one()
    if days[0] != (last - first).days + 1:
        return "nocmp", unknown, ai_ads
    return ("ok" if days[1] == humans else "differ"), unknown, ai_ads


def _human_gaps(db: Session, client_id, subject: str) -> str:
    from echo_api import metric_days

    last = metric_days._today() - timedelta(days=metric_days.DAY_SOURCES["goals"])
    rows = metric_days.day_rows(db, client_id, "goals", subject, last - timedelta(days=27), last)
    return str(sum(metric_days.without_humans(metric_days._data(r)) for r in rows.values())) if rows else "-"


def _pages_flags(db: Session, client_id, site: Site | None, row: SiteMetric | None) -> dict:
    """Признаки страниц сайта (решение 872) без значений и адресов, для живой сверки на счетчике Лиды, по окну 28 дней:
    pages= ok, error:<код> (основной код или подробность отчета), skipped:<причина>, - (не собирались для нынешнего
    счетчика); pagesum= ok (визиты всех страниц окна равны визитам без роботов источника goals за то же окно: страница
    входа не теряет визитов), differ, nocmp (окна разные или числа нет), -; pageown= all (не меньше 99 процентов
    визитов с известным адресом входа на сайте клиента), most (от половины), some (меньше половины), none, -;
    pageblog= yes или no (есть страницы группы «Статьи блога»: внутри site.blog_url или, без него, раздела с обычным
    именем), -. Для разбора без значений (решение 872, уточнение после живой сверки на Лиде 18.12): pagenp= и pageoth=
    доля визитов без адреса входа и визитов на чужие имена сайта среди всех визитов окна (none: 0, low: меньше 10
    процентов, some: меньше половины, most: от половины; - без итога и при обрезанном отчете, где адреса остатка
    неизвестны); pageseg= yes или no (есть ли среди до 500 страниц снимка строки внутри раздела с обычным именем,
    BLOG_SEGMENTS, независимо от site.blog_url; адреса, сведенные к «*», не считаются); pageblogby= site (раздел
    статей указан) или names;
    pagerows= 0, 1-9, 10-99, 100+ (число страниц окна). Просмотры страниц (решение 1042: ставит ли счетчик
    просмотры там, где визиты не начинаются): pvrows= 0, 1-9, 10-99, 100+ (своих страниц с просмотрами); pvblog= и
    pvseg= yes (есть просмотры страниц группы «Статьи блога» и раздела с обычным именем), no, cut (не найдено, но
    отчет просмотров больше одной страницы), error:<код> у pvblog при сбое отчета просмотров, -. pvblog=no значит
    «счетчик на страницах блога не ставит просмотры» только при pageblogby=site или блоге в разделе с обычным именем:
    блог на поддомене (раздел статей в корне другого имени) эти признаки не различают. Страницы по дням (Issue #760):
    pagedays= сколько дней подряд собрано, считая от последнего; pagedaysum= ok (визиты дней за окно 28 дней равны
    снимку), near (разница до 2 процентов: поздние поправки Метрики старше недели входят только в снимок), differ,
    nocmp (дни окна собраны не все). pagefound= сколько страниц люди находят в поиске в окне для выводов
    (решение 2160, визитов не меньше article_review.FOUND_VISITS): 0, 1-9, 10-99, 100+; - окна нет.
    humangaps= у скольких из последних 28 собранных дней есть визиты, но нет визитов без роботов (Issue #2166)."""
    out = {"pages": "-", "pagesum": "-", "pageown": "-", "pageblog": "-", "pagenp": "-", "pageoth": "-",
           "pageseg": "-", "pageblogby": "-", "pagerows": "-", "pvrows": "-", "pvblog": "-", "pvseg": "-",
           "pagedays": "-", "pagedaysum": "-", "pagefound": "-", "humangaps": "-"}
    subject = sh.subject_of("goals", site) if site is not None else None
    if subject is not None:
        out["humangaps"] = _human_gaps(db, client_id, subject)
    win = db.get(SitePageWindow, (client_id, "28"))
    if win is None or subject is None or win.subject != subject:
        return out
    stored = spd.collected(db, client_id, subject)
    window = sp.closed(db, client_id, subject, now().date())
    if window is not None:
        out["pagefound"] = _rows(sum(n >= article_review.FOUND_VISITS for _key, n in window["rows"]))
    out["pagedays"] = str((stored[1] - stored[0]).days + 1) if stored else "0"
    if win.status == "error":
        code, _, detail = (win.error or "error").partition(":")
        word = detail or code
        out["pages"] = "error:" + (word if re.fullmatch(r"[a-z_]{1,40}", word) else "other")
        return out
    if win.status == "skipped":
        out["pages"] = "skipped:" + (win.error if win.error in ("start_unknown", "too_early") else "other")
        return out
    out["pages"] = "ok"
    cur = (win.data or {}).get("cur") or {}
    total = (cur.get("total") or [None])[0]
    data = (row.data if row is not None and row.subject == subject else None) or {}
    humans = data.get("visits_no_robots") if isinstance(data, dict) else None
    same = (row is not None and row.period_from is not None and row.period_to is not None
            and row.period_from.astimezone(sh.MSK).date() == win.first_day
            and row.period_to.astimezone(sh.MSK).date() == win.last_day)
    by_days = spd.snapshot(db, client_id, subject, win.first_day, win.last_day, None) \
        if win.first_day and win.last_day else None
    if by_days is None or total is None:
        out["pagedaysum"] = "nocmp"
    else:
        gap = abs(by_days.data["cur"]["total"][0] - total)
        out["pagedaysum"] = "ok" if gap == 0 else "near" if gap * 50 <= total else "differ"
    out["pagesum"] = "nocmp" if humans is None or total is None or not same else (
        "ok" if humans == total else "differ")
    # обрезанный отчет (cut): остаток до итога считается своим, его страницы неизвестны
    rows = cur.get("rows") or []
    own = sum(r[1] for r in rows) + ((cur.get("rest") or [0, 0])[1]) + ((cur.get("cut") or [0])[0] or 0)
    no_page = (cur.get("no_page") or [0])[0] or 0
    other = (cur.get("other") or [0])[0] or 0
    known = (total or 0) - no_page  # визиты без адреса входа не «чужие»: их страница неизвестна
    if known > 0:
        share = own / known
        out["pageown"] = "all" if share >= 0.99 else "most" if share >= 0.5 else "some" if own else "none"
    # обрезанный отчет: адреса входа остатка неизвестны (доля без адреса и чужих имен не ноль, а «нет данных»)
    if total and cur.get("cut") is None and cur.get("no_page") is not None:
        out["pagenp"], out["pageoth"] = _share(no_page, total), _share(other, total)
    blog = sp._blog_prefix(site)
    out["pageblog"] = "yes" if any(sp._group(r[0], {}, blog) == "blog" for r in rows) else "no"
    out["pageseg"] = "yes" if any(sp._group(r[0], {}, None) == "blog" for r in rows) else "no"
    out["pageblogby"] = "site" if blog else "names"
    out["pagerows"] = _rows(cur.get("pages"))
    seen = cur.get("views")
    if isinstance(seen, dict) and "error" in seen:
        code = str(seen["error"])
        out["pvblog"] = "error:" + (code if re.fullmatch(r"[a-z_:]{1,60}", code) else "other")
    elif isinstance(seen, dict):
        out["pvrows"] = _rows(seen.get("pages"))
        for flag, key in (("pvblog", "blog"), ("pvseg", "seg")):
            out[flag] = "yes" if seen.get(key) else "cut" if seen.get("cut") else "no"
    return out


def _rows(n) -> str:
    """Число страниц словом (решение 110: значений в публичном журнале нет)."""
    if isinstance(n, bool) or not isinstance(n, int):
        return "-"
    return "0" if n == 0 else "1-9" if n < 10 else "10-99" if n < 100 else "100+"


def _share(part: int, whole: int) -> str:
    """Доля словом без числа (решение 110: значений в публичном журнале нет)."""
    if not part:
        return "none"
    return "low" if part * 10 < whole else "some" if part * 2 < whole else "most"


# почему у заявок не выбраны цели (lead_goals.state): человек намеренно оставил пусто; целей в счетчике нет; есть, но
# однозначных нет или их больше предела. Иначе not_checked: сборщик еще не читал цели этого счетчика
LEADS_WHY = {lead_goals.DECLINED: "by_human", lead_goals.NO_GOALS: "no_goals", lead_goals.UNCLEAR: "unclear"}


def _source(key: str, built: dict | None, row: SiteMetric | None, wm: WmSync | None, why: str = "not_checked") -> dict:
    """Одна строка сводки: статус как у клиента плюс даты и итог попытки. Значения показателей не читаются.

    Источники Google (решение 110, п. 4) печатаются не шире, чем видит поддержка (`hide_google_numbers`): статус и
    причина после этого правила, без счета показателей, даты и периода данных Google; итог попытки только `done` или
    код сбоя (факт «Google не вернул строк» и `no_rows` скрыты). Время попытки наше: оно показывает, что сборщик
    ходил. why: почему не выбраны цели-заявки (LEADS_WHY), без номеров и названий целей."""
    if built is None:
        return {"key": key, "status": "other", "reason": "not_built"}
    google = key in sh.GOOGLE_KEYS
    if google:
        built = sh.hide_google_numbers(built)
    items = built.get("items") or []
    period = built.get("period") or {}
    out = {
        "key": key,
        "status": _code(built.get("status"), STATUSES),
        "reason": _code(built.get("reason")),
        # только счет непустых показателей: сами числа в сводку не попадают
        # у заявок текст «цели не выбраны» или «нет данных» это не значение: он идет отдельным признаком leads=
        "values": sum(1 for i in items if i.get("value") is not None
                      or (i.get("text") is not None and i.get("key") != "leads")),
        "total": len(items),
        "data": _date(built.get("observed_at")),
        "period": "%s..%s" % (_date(period.get("from")), _date(period.get("to"))) if period else "-",
    }
    if key == "goals":
        # признаки без значений (решение 110): отличаются ли визиты без роботов от визитов с роботами (живая проверка
        # фильтра роботов, Issue #606) и что с заявками (Issue #603): число есть, цели не выбраны или нет данных
        stored = (row.data if row is not None else None) or {}
        stored = stored if isinstance(stored, dict) else {}
        with_robots, without = stored.get("visits"), stored.get("visits_no_robots")
        out["robots"] = ("-" if with_robots is None or without is None
                         else "differ" if with_robots != without else "same")
        lead = next((i for i in items if i.get("key") == "leads"), None)
        out["leads"] = ("-" if lead is None else "ok" if lead.get("value") is not None
                        else "not_chosen:" + why if lead.get("text") == sh.LEADS_NOT_CHOSEN else "no_data")
    if key == "sitemap":
        out["attempt"] = _moment(wm.attempted_at) if wm else "-"
        out["result"] = _code(wm.submit_status, SITEMAP_SENT) if wm else "-"
        out["read"] = _code(wm.read_status, SITEMAP_READ) if wm else "-"
    else:
        out["attempt"] = _moment(row.attempted_at) if row else "-"
        out["result"] = ("ok" if row.status == "ok" else _code(row.error, sh.ERROR_CODES)) if row else "-"
    if google:
        out.update(values=None, data="-", period="-")
        if row is not None:
            out["result"] = "done" if row.status == "ok" or row.error == "no_rows" else _code(row.error, sh.ERROR_CODES)
    return out


def client_view(db: Session, number: int, client: Client) -> dict:
    site = db.scalar(select(Site).where(Site.client_id == client.id))
    yandex = conns.get(db, client.id)
    google = conns.get(db, client.id, provider=conns.GOOGLE)
    built = {s["key"]: s for s in sh.build(db, client.id)["sources"]}
    rows = {r.source: r for r in db.scalars(select(SiteMetric).where(SiteMetric.client_id == client.id))}
    wm = db.get(WmSync, client.id)
    granted = go.granted_set(google.scopes) if google is not None else set()
    out = {
        "n": number,
        "internal": INTERNAL_SITES.get(_host(site.url if site else None), "no"),
        "site": _yes(site is not None),
        "selected": {
            "metrika_counter": _yes(site and site.metrika_counter_id),
            "webmaster_host": _yes(site and site.webmaster_host_id),
            "gsc_site": _yes(site and site.gsc_site_url),
            "ga4_property": _yes(site and site.ga4_property_id),
        },
        "wm_state": _code(site.wm_state if site else None, WM_STATES),
        "yandex": _connection(yandex),
        "google": dict(_connection(google), gsc=_yes(go.GSC_SCOPE in granted), ga4=_yes(go.GA4_SCOPE in granted)),
        "groups": [],
    }
    why = LEADS_WHY.get(lead_goals.state(site) or "", "not_checked")
    for group, keys in GROUPS:
        out["groups"].append((group, [_source(k, built.get(k), rows.get(k), wm, why) for k in keys]))
    out["report"] = _report(db, client.id)
    out["month_report"] = _month_report(db, client.id)
    out["search_split"] = _search_split(db, client.id)
    out["publish"] = _publish(db, client.id, site)
    out["channels"] = _channels(db, client.id)
    out["members"] = _members(db, client.id)
    goals = next(src for g, items in out["groups"] if g == "metrika" for src in items if src["key"] == "goals")
    goals["sources"], goals["unknown"], goals["ai_ads"] = _sources_flags(db, client.id, site, rows.get("goals"))
    goals.update(_pages_flags(db, client.id, site, rows.get("goals")))
    out["days"] = _days(db, client.id)
    out["fresh"] = _fresh(db, client.id)
    out["analysis"] = _analysis(db, client.id, client.internal)
    out["cycle"] = _cycle(db, client)
    out["auto"] = _auto(db, client)
    out["brief"] = _brief(db, client.id)
    out["company"] = _company(db, client.id, site, client.internal)
    out["baseline"] = _baseline(db, client.id)
    out["google_data"] = _google_data(db, client.id, google)
    out["page_watch"] = _page_watch(db, client, site)
    out["page_lift"] = _page_lift(db, client)
    out["recrawl"] = _recrawl(db, client.id)
    if client.internal and out["internal"] == OPEN_SITE:
        out["yandex_pages"] = _yandex_pages(db, client.id, site)
    return out


def _page_lift(db: Session, client: Client) -> str | None:
    """Страницы с мест 11-30 (Issue #2054): есть ли кого поднимать и чем кончились ссылки. Журнал открытый: у внешнего
    клиента не пишем ничего."""
    if not client.internal:
        return None
    try:
        got = page_lift.summary(db, client.id)
    except Exception as exc:  # noqa: BLE001 - строка необязательна; наружу только имя класса
        db.rollback()
        return "failed (%s)" % _code(type(exc).__name__.lower())
    yes = {k: "yes" if got[k] else "no" for k in ("yandex", "google", "reach")}
    return "yandex=%(yandex)s google=%(google)s reach=%(reach)s " % yes + "results=" + (
        ",".join("%s:%s" % (k, _rows(n)) for k, n in sorted(got["results"].items())) or "no")


def _recrawl(db: Session, client_id) -> dict | None:
    try:
        return webmaster_recrawl.summary(db, client_id)
    except Exception:  # noqa: BLE001 - строка необязательна: остальная сводка клиента важнее
        db.rollback()
        return None


def _analysis(db: Session, client_id, internal: bool) -> list[tuple[str, str, str]]:
    """Этапы анализа бизнеса и сайта (решение 958): [(этап, состояние, причина)] только кодами, без чисел и адресов.
    Как и у `cycle`, у внешнего клиента без проверки оплаты: журнал публичный (Issue 1380)."""
    try:
        auto = os.getenv("ECHO_SITE_AUTO_PLAN", "on").strip().lower() != "off"
        with nullcontext() if internal else work_access.unchecked():
            one = client_analysis.stages(db, [client_id], auto)[client_id]
    except Exception:  # noqa: BLE001 - строка анализа необязательна: остальная сводка клиента важнее
        db.rollback()
        return []
    return [(k, _code(one[k]["state"], ANALYSIS_STATES), _code(one[k]["reason"], client_analysis.REASONS))
            for k in client_analysis.KEYS]


LINE_MAX = 300  # предел строки в ops/echo-ctl: длиннее отвергает весь вывод


def _fit(line: str) -> str:
    """Строка длиннее предела ops/echo-ctl заменяется пометкой: иначе сводка пропала бы у всех клиентов. Применяется ко
    всем строкам сводки (render, Issue #773)."""
    return line if len(line) <= LINE_MAX else line.split(":", 1)[0] + ": too_long"


_COUNT = re.compile(r"[a-z_]{1,40}:\d{1,6}")


def _compound(value) -> str:
    """Код из частей через точку (fix_metrika.token_rejected): каждая часть проверяется как код."""
    if value is None or value == "":
        return "-"
    return ".".join(_code(part) for part in str(value).split(".")[:3])


def _cycle(db: Session, client: Client) -> dict:
    """Ход работы клиента (client_progress, поручение 18.12, направление 6): пакет, бриф, страницы, набор тем, план,
    ymyl, передача в подготовку статей, статьи и публикации по статусам, шаги, которые мешают дальше, и кто действует.
    Только коды из закрытых наборов и числа; свой сбой не роняет остальную сводку клиента."""
    try:
        # Журнал запуска публичный, а коды после проверки допуска выдали бы, оплачен ли внешний клиент (Issue 1380):
        # его ход считается без проверки оплаты. Карточка админки показывает настоящее состояние.
        with nullcontext() if client.internal else work_access.unchecked():
            codes = progress.build(db, client)["codes"]
    except Exception as exc:  # noqa: BLE001 - текст ошибки наружу не идет, только имя класса
        db.rollback()
        return {"error": _code(type(exc).__name__.lower())}
    blocked = "-" if codes["blocked"] == "-" else ",".join(
        "%s/%s" % (_code(k), _code(w)) for k, w in (x.split("/", 1) for x in codes["blocked"].split(",")))

    def counts(text: str) -> str:
        return ",".join(x if _COUNT.fullmatch(x) else "other" for x in text.split(",")) if text != "0" else "0"

    apm = codes["articles_per_month"]
    return {"service": _code(codes["service"]), "blocked": blocked,
            "package": _code(codes["package"], ("none", "active", "ended")),
            "cap": _code(codes["cap"]), "per_month": str(apm) if isinstance(apm, int) else "-",
            "brief": _code(codes["brief"]), "pages": _code(codes["pages"]),
            "index": _code(codes["index"]),
            "topics": _code(codes["topics"], ("none", "loaded", "stale")), "review_left": int(codes["review_left"]),
            "plan": _code(codes["plan"]), "ymyl_left": int(codes["ymyl_left"]), "handoff": _compound(codes["handoff"]),
            "articles": counts(codes["articles"]), "pubs": counts(codes["pubs"])}


def _auto(db: Session, client: Client) -> dict:
    """Почему статьи клиента не выходят сами: правила режима (service_activation), но все причины сразу, а не первая.
    Лимиты пакета считаются, только когда другого запрета нет. Только чтение и только коды; свой сбой не роняет
    остальную сводку клиента. Журнал запуска публичный, а режим внешнего клиента зависит от оплаты: о нем одно
    постоянное слово. У внутреннего проекта оплаты нет."""
    if not client.internal:
        return {"external": True}
    try:
        moment = now()
        on = moment.astimezone(spk.MSK).date()
        hold = []
        site = db.scalar(select(Site).where(Site.client_id == client.id))
        pkg = spk.open_package(db, client.id)
        activation = sa.current(db, client.id)
        if service_hold.service_hold(db, client.id) is not None:
            hold.append("service_hold")
        if client.publishing_paused_at is not None:
            hold.append("publishing_paused")
        if site is None:
            hold.append("no_site")
        elif sa.site_changed(db, client.id, site):
            hold.append("address")
        if site_target(db, client.id)["reason"] == "manual_section":
            hold.append("manual_section")
        if sa.client_approves(db, client):
            hold.append("switched_off" if activation is not None else "moved")
        if pkg is not None and on < pkg.started_on:
            hold.append("not_started")
        if not sa.contract_ok(db, client, site, pkg, on):
            hold.append("contract")
        if not hold:
            assert site is not None and pkg is not None  # иначе уже есть no_site или contract
            why = sa.eligibility(db, client.id, site.id, pkg.id, on)
            hold += [why] if why is not None else []
        total = db.scalar(select(func.count()).select_from(Article).where(
            Article.client_id == client.id, Article.status == "in_review", Article.withdrawn_at.is_(None))) or 0
        ready = len(service_publication.acceptable_ids(db, client.id))
        mode = service_publication.releases(db, client.id, moment)
        watch = db.get(PageWatch, client.id)
        blocked = page_watch_gate.holds(watch, moment)
        new = ("-" if watch is None or not (watch.enabled or blocked) else "go" if not blocked
               else "auto" if page_watch_gate.held_by(watch) else "owner")
    except Exception as exc:  # noqa: BLE001 - текст ошибки наружу не идет, только имя класса
        db.rollback()
        return {"error": _code(type(exc).__name__.lower())}
    return {"mode": "on" if mode else "off", "hold": ",".join(_code(x) for x in hold) or "-",
            "ready": ready, "client": total - ready, "new": new}


def _brief(db: Session, client_id) -> dict:
    """Подтверждение облачного брифа: «не было» и «было, но текст с тех пор изменился» в `cycle` выглядят одинаково
    (not_approved), а действие нужно разное. Хеш одобрения код не стирает (brief.approve_public), поэтому пустой хеш
    означает, что подтверждения не было."""
    try:
        row = db.get(Brief, client_id)
        approval = "none"
        if row is not None and row.approved_sha:
            approval = "current" if brief.public_state(db, client_id, row)["approved"] else "stale"
        plan = db.scalar(select(func.max(Strategy.approved_at)).where(Strategy.client_id == client_id))
    except Exception as exc:  # noqa: BLE001 - строка необязательна; текст ошибки наружу не идет, только имя класса
        db.rollback()
        return {"error": _code(type(exc).__name__.lower())}
    return {"approval": approval, "approved": _moment(row.approved_at if row else None),
            "saved": _moment(row.updated_at if row else None), "exported": _moment(row.exported_at if row else None),
            "plan_approved": _moment(plan)}


# чем кончилась последняя проверка сайта: начало причины из site_probe и audit_crawl -> код (текст в журнал не идет)
SITE_FAIL = (
    ("Сайт с таким адресом не найден", "dns"), ("Имя сайта не разрешилось", "timeout"), ("Время проверки", "timeout"),
    ("Сайт не ответил вовремя", "timeout"), ("Ошибка сертификата", "tls"), ("Сайт недоступен", "connection"),
    ("Слишком много редиректов", "redirects"), ("Редирект", "redirects"),
    ("Адрес ведет на другой сайт", "foreign_host"),
    ("Адрес сайта внутренний", "blocked_address"), ("главная сайта не открылась", "home_closed"),
    ("главная ответила ошибкой", "home_error"), ("robots.txt сайта недоступен", "robots_error"),
    ("robots.txt сайта закрывает", "robots_closed"), ("страницы не открылись", "pages_closed"),
    ("сайт сейчас проверяется", "busy"), ("Проверка сайта несколько раз", "interrupted"),
    ("Прошлая проверка сайта прервалась", "interrupted"), ("внутренняя ошибка", "internal"),
    ("Внутренняя ошибка", "internal"),
)


def _site_fail(row: SitePlan | None, site: Site | None) -> str:
    if row is None or site is None or row.site_url != site.url:
        return "-"
    result = plan_svc.own_result(row.result, site.url) or {}
    if result.get("status") != "no_data":
        return "-"
    reason = str(result.get("reason") or "")
    return next((code for start, code in SITE_FAIL if reason.startswith(start)), "other")


def _company(db: Session, client_id, site: Site | None, internal: bool) -> dict:
    """Черновик «О компании» по сайту: почему анкета пуста. Только коды, названия полей анкеты и порядок чисел."""
    try:
        # черновика еще нет: «собирается» или «не начнется» зависит от оплаты, а журнал публичный (Issue 1380)
        with nullcontext() if internal else work_access.unchecked():
            draft = company_profile_service.draft_state(db, client_id)
        host = company_profile_service.host_key(site.url if site else None)
        run = company_profile_service._latest_run(db, client_id, host) if host else None
        row = db.get(CompanyProfileDraft, client_id)
        row = row if row is not None and row.host == host else None
        plan = db.get(SitePlan, client_id)
    except Exception as exc:  # noqa: BLE001 - строка необязательна; текст ошибки наружу не идет, только имя класса
        db.rollback()
        return {"error": _code(type(exc).__name__.lower())}
    return {"draft": _code(draft["state"] if draft else None, company_profile_service.DRAFT_STATES),
            "missing": ",".join(draft["missing"]) or "-" if draft else "-",
            "run": _code(company_profile_service._effective_status(run)), "reason": _code(run.reason if run else None),
            "pages": _rows(run.pages_read if run else None), "facts": _rows(run.facts_count if run else None),
            "rules": run.extractor_version if run else 0, "opened": "yes" if row and row.first_opened_at else "no",
            "confirmed": "yes" if row and row.confirmed_at else "no", "site": _site_fail(plan, site)}


def _baseline(db: Session, client_id) -> str:
    """Состояние исходного среза кодом; свой сбой не роняет остальную сводку клиента."""
    try:
        return _code(sb.list_states(db, [client_id])[client_id]["state"])
    except Exception:  # noqa: BLE001 - строка необязательна; текст ошибки наружу не идет
        db.rollback()
        return "failed"


# строки Google исходного среза: запись закрыта в Issue #502, прежние остались (site_baseline.ORIGINS)
BASELINE_GOOGLE = ("google_search_console", "google_ga4")
# версия стратегии хранит числа Google: у строки источника Google в «Текущем состоянии» непустой список показателей
_STRATEGY_GOOGLE = "$.state[*] ? (%s).items[*]" % " || ".join('@.key == "%s"' % key for key, _, _ in st.GOOGLE_SOURCES)


def _google_data(db: Session, client_id, conn: Connection | None) -> dict:
    """Способ подключения Google и остатки его данных (Issue #1508) счетчиками; свой сбой не роняет сводку клиента."""
    live = conn if conn is not None and conn.status != "revoked" else None
    try:
        def count(model, *where) -> int:
            return db.scalar(select(func.count()).select_from(model).where(model.client_id == client_id, *where)) or 0

        out = {"via": "none" if live is None else "link" if live.delegated_domain else "cabinet",
               "since": _moment(live.attempt_at or live.created_at) if live else "-", "strategies": "-", "rows": "-",
               "baseline": count(SiteBaselineItem, SiteBaselineItem.origin.in_(BASELINE_GOOGLE))}
        if live is None:
            out["strategies"] = count(Strategy, func.jsonb_path_exists(
                Strategy.result, cast(literal(_STRATEGY_GOOGLE), JSONPATH)))
            out["rows"] = sum((
                count(SiteMetric, SiteMetric.source.in_(conns.GOOGLE_METRIC_SOURCES)),
                count(SiteMetricHistory, SiteMetricHistory.source.in_(conns.GOOGLE_METRIC_SOURCES)),
                count(ArticleResult, ArticleResult.source == "google_search"),
                count(ArticleWindow, ArticleWindow.source.in_(("google_search", "google_genai"))),
                count(ArticleDay, ArticleDay.source == "google_search"),
                count(WeeklyReportPart, WeeklyReportPart.google),
                count(MonthlyReportPart, MonthlyReportPart.google),
                count(WeeklySignal, WeeklySignal.google),
                count(SearchSplit, SearchSplit.system == conns.GOOGLE),
                # проверка страниц (page_watch_gate.forget): сама строка page_watch остается, считаются ее итоги
                count(PageWatchPage), count(PageWatchDay), count(PageTrial),
                count(SearchProblem, SearchProblem.engine == "google"),
                count(PageLift, PageLift.engine == "google"),
                # улучшение страниц: строка остается, стираются числа и итог
                count(PageImprove, or_(PageImprove.base.is_not(None), PageImprove.after.is_not(None),
                                       PageImprove.result.is_not(None))),
                count(PageWatch, or_(*(column.is_not(None) for column in (
                    PageWatch.subject, PageWatch.run_at, PageWatch.total, PageWatch.checked, PageWatch.indexed,
                    PageWatch.gate_at, PageWatch.numbers_at)))),
                count(GoogleSite)))
        return out
    except Exception as exc:  # noqa: BLE001 - строка необязательна; текст ошибки наружу не идет, только имя класса
        db.rollback()
        return {"error": _code(type(exc).__name__.lower())}


def _page_watch(db: Session, client: Client, site) -> dict:
    """Проверка страниц и найденные причины кодами; свой сбой не роняет сводку клиента."""
    try:
        row = db.get(PageWatch, client.id)
        by_hand = page_watch.off_by_hand(db, client.id)
        found = search_problems.view(db, client.id, site)
        own = db.get(PageCheck, client.id)
    except Exception as exc:  # noqa: BLE001 - строка необязательна; текст ошибки наружу не идет, только имя класса
        db.rollback()
        return {"error": _code(type(exc).__name__.lower())}
    codes: dict[str, list] = {"google": [], "yandex": [], "site": []}
    for p in found:
        codes[p["engine"]].append(_code(p["code"].lower().replace(":", "_")))
    return {"state": "on" if row and row.enabled else "by_owner" if by_hand else "off",
            "run": _moment(row.run_at if row else None), "status": (row.run_status if row else None) or "-",
            "why": _code(row.run_error) if row and row.run_error else "-",
            # журнал открытый: что нашли у клиента, видно только в его кабинете
            "google": ("yes" if codes["google"] else "no") if client.internal else "-",
            "yandex": (",".join(codes["yandex"]) or "no") if client.internal else "-",
            "site": (",".join(codes["site"]) or "no") if client.internal else "-",
            "check": _moment(own.run_at if own else None),
            "check_why": _code(own.run_error) if own and own.run_error else "-"}


_PATH = re.compile(r"/[a-z0-9_./-]{0,150}")  # вид адресов наших страниц, остальное «other»


def _yandex_pages(db: Session, client_id, site: Site | None) -> dict:
    """Последние события страниц в поиске Яндекса (снимок Вебмастера): по датам видно, старое это или нынешнее."""
    try:
        snap = db.scalar(select(WmSnapshot).where(
            WmSnapshot.client_id == client_id, WmSnapshot.kind == "events", WmSnapshot.items.is_not(None),
            WmSnapshot.host_id == site.webmaster_host_id)) if site is not None else None
        if site is None or snap is None:
            return {"read": "-", "truncated": "-", "rows": [], "total": 0, "removed": 0}
        found = search_problems.last_events(db, site.id, snap, now())
        rows = []
        for row, why in sorted(found, key=lambda pair: pair[1] is None):  # порядок по дате внутри групп сохраняется
            path = urlsplit(row["url"]).path or "/"
            rows.append({"event": _code((row.get("event") or "").lower()), "counted": _yes(why),
                         "why": _code((row.get("excluded_url_status") or "").lower()),
                         "at": _wm_moment(row.get("event_date")), "seen": _wm_moment(row.get("last_access")),
                         "http": row.get("bad_http_status") or "-", "path": path if _PATH.fullmatch(path) else "other"})
        return {"read": _moment(snap.fetched_at), "truncated": _yes(snap.truncated), "rows": rows[:YANDEX_PAGES],
                "total": len(rows), "removed": sum(1 for _, why in found if why)}
    except Exception as exc:  # noqa: BLE001 - строки необязательны; текст ошибки наружу не идет, только имя класса
        db.rollback()
        return {"error": _code(type(exc).__name__.lower())}


def _wm_moment(value: str | None) -> str:
    try:
        return _moment(datetime.fromisoformat(value)) if value else "-"
    except (ValueError, OverflowError):  # одна странная дата не прячет остальные страницы
        return "other"


def _members(db: Session, client_id) -> dict:
    """Кто в клиенте, без имен и адресов: сколько людей, сколько владельцев, у скольких вход по почте и через Яндекс ID,
    сколько сотрудников платформы. Нужна, чтобы отличить двух клиентов с одним сайтом (Issue #899) по способу входа."""
    rows = db.execute(select(Membership.role, AppUser.email, AppUser.yandex_uid, AppUser.platform_role)
                      .join(AppUser, AppUser.id == Membership.user_id).where(Membership.client_id == client_id)).all()
    return {"total": len(rows), "owners": sum(1 for r in rows if r[0] == "owner"),
            "email": sum(1 for r in rows if r[1]), "yandex": sum(1 for r in rows if r[2]),
            "staff": sum(1 for r in rows if r[3] in ("admin", "super_admin"))}


def _publish(db: Session, client_id, site) -> dict:
    """Подключение автоматической публикации, как его видит клиент (publish_connection.status, решение 849): движок
    сайта, ответ «где выходят статьи», состояние, вид канала, причина, чего ждем, кому передано, доступ к репозиторию
    и подтвержден ли формат статьи. Только короткие коды: движок, место, состояние, вид и способ из закрытых списков,
    причина и «чего ждем» по шаблону кода (иначе `other`); адресов нет."""
    if site is None:
        return {"engine": "-", "place": "-", "state": "-", "kind": "-", "reason": "-", "fix": "-", "handoff": "-",
                "repo": "-", "format": "-"}
    got = pc.status(db, client_id)
    row = repo_access.get(db, client_id)
    repo = "-"
    if row is not None and row.status != "revoked":
        repo = "%s/%s" % (_code(row.status, CONN_STATUSES), _code(row.method, REPO_METHODS))
    return {
        "engine": _code(site.engine, PUBLISH_ENGINES), "place": _code(site.blog_place, PUBLISH_PLACES),
        "state": _code(got.get("state"), frozenset(pc.STATES)),
        "kind": _code(got.get("kind"), PUBLISH_KINDS), "reason": _code(got.get("reason")),
        "fix": _code(got.get("fix")), "handoff": _code(got.get("handoff"), frozenset(pc.HANDOFFS)),
        "repo": repo, "format": _yes(row is not None and row.format_confirmed_at is not None) if repo != "-" else "-",
    }


def _channels(db: Session, client_id) -> str:
    """Уходят ли анонсы и PR статей сами: `площадка=подключение/анонсы` для каждого канала и слияние PR."""
    got = []
    for channel, model in (("tg", TgChannel), ("vk", VkChannelAccess), ("threads", ThreadsChannelAccess)):
        status = db.scalar(select(model.status).where(model.client_id == client_id))
        if status is None or status == "revoked":
            got.append("%s=-" % channel)
        else:
            got.append("%s=%s/%s" % (channel, _code(status, CONN_STATUSES),
                                     "on" if crosspost.enabled(db, client_id, channel) else "off"))
    repo = repo_access.get(db, client_id)
    merge = "-" if repo is None or repo.status == "revoked" else "auto" if repo_access.auto_merge_on(repo) else "manual"
    return " ".join([*got, "merge=" + merge])


DAY_KEYS = ("goals", "search", "google_search", "google_genai", "google_traffic")
PERIOD_REASONS = frozenset({"not_collected_yet", "days_not_collected_yet", "incomplete_period", "history_short",
                            "support_hidden", "site_missing", "host_not_selected", "counter_not_selected",
                            "google_not_connected", "google_scope_not_granted", "gsc_not_selected", "ga4_not_selected",
                            "subject_changed", "data_unreadable", "internal", "metrika_no_visits",
                            *(sh.ERROR_CODES - {"no_rows"})})


def _days(db: Session, client_id) -> list[dict]:
    """Числа по дням (Issue #643, решение 805): итог периодов 28 и 90 дней, как его видит клиент в «Аналитике», и
    сколько дней 90-дневного периода не собрано. Только коды и счетчики дней; Google как в режиме поддержки (решение
    110, п. 4): «есть числа» видно как support_hidden, без счетчиков дней и даты начала данных."""
    from echo_api import metric_days as md

    out = []
    for key in DAY_KEYS:
        item = {"key": key}
        for period in ("28", "90"):
            try:
                got = md.periods(db, client_id, key, period)
                if key in sh.GOOGLE_KEYS:
                    got = md.hide_google(got)  # Google не шире, чем видит поддержка (решение 110, п. 4)
            except Exception as exc:  # noqa: BLE001 - один источник не скрывает остальных; текст ошибки наружу не идет
                db.rollback()
                item["p" + period] = "failed/" + _code(type(exc).__name__.lower())
                continue
            item["p" + period] = "%s/%s" % (_code(got["status"], STATUSES), _code(got["reason"], PERIOD_REASONS))
            if period == "90":
                cur = got.get("current") or {}
                item["missing"] = str(int(cur["days_missing"])) if isinstance(cur.get("days_missing"), int) else "-"
                if key not in sh.GOOGLE_KEYS:
                    item["empty"] = str(int(cur["days_empty"])) if isinstance(cur.get("days_empty"), int) else "-"
                    item["since"] = _date(got.get("data_from"))
                    # точек графика за 90 дней (Issue #808): дней с числами из скольких дней периода, без значений
                    pts = got.get("days") or []
                    item["chart"] = "%d/%d" % (sum(1 for p in pts if p.get("state") == "ok"), len(pts)) if pts else "-"
        out.append(item)
    return out


FRESH_STATUSES = frozenset({"ok", "pending", "stale", "no_data", "error", "action_required", "not_connected",
                            "not_supported"})
FRESH_REASONS = frozenset({"fresh_loading", "fresh_not_loaded", "fresh_no_visits", "fresh_no_rows", "webmaster_delay",
                           "counter_not_selected", "host_not_selected", "site_missing", "google_not_connected",
                           "gsc_not_selected", "ga4_not_selected", "google_scope_not_granted", "support_hidden",
                           "token_rejected", "rate_limited", "unavailable", "bad_response", "not_found", "forbidden",
                           "scope_missing", "quota_exceeded", "app_unavailable", "timeout", "not_active", "error",
                           "internal"})


def _fresh(db: Session, client_id) -> list[dict]:
    """Оперативные числа (решение 937): статус и причина, дней с числами из 7, есть ли числа сегодня (визиты, клики или
    сеансы больше нуля), когда обновлено. Без значений; Google как в режиме поддержки (решение 110, п. 4)."""
    from echo_api import fresh_numbers as fn

    body = fn.hide_google(fn.view(db, client_id))
    out = []
    for s in body["sources"]:
        if s["source"] not in fn.OPERATIVE:
            continue
        week = s.get("week") or {}
        today = (s.get("today") or {}).get("values") or {}
        main = {"goals": "visits", "google_search": "impressions", "google_traffic": "sessions"}[s["source"]]
        out.append({"key": s["source"], "status": _code(s["status"], FRESH_STATUSES),
                    "reason": _code(s["reason"], FRESH_REASONS),
                    "last_error": _code(s.get("last_error"), FRESH_REASONS),
                    "days": "%s/%s" % (week.get("days_with_data", "-"), week.get("days", "-")) if week else "-",
                    "today": _yes(isinstance(today.get(main), int | float) and today[main] > 0) if s["today"] else "-",
                    "fetched": _moment(datetime.fromisoformat(s["fetched_at"])) if s.get("fetched_at") else "-"})
    return out


REPORT_STATES = frozenset({"ok", "partial", "waiting", "late", "skipped", "no_sources", "error"})
REPORT_REASONS = frozenset({"no_data_yet", "sources_incomplete", "not_built"})
# sent=: отправка текста отчета в Telegram (Issue #722): ok отправлено, queued ждет окна 10:00-20:00 МСК, no_bot бот не
# настроен (текст ждет и истечет), no_chat нет чата с видом weekly_report, expired не ушло за 48 часов, unknown исход
# отправки неизвестен (повтора нет), failed отказ Telegram, skipped сказать нечего, cancelled отменено (пауза, отвязка,
# снятая галочка, остановка), - пока нет строк
REPORT_SENT = frozenset({"ok", "queued", "no_bot", "no_chat", "expired", "unknown", "failed", "skipped", "cancelled",
                         "-"})


REPORT_WHY = ("error", "stale", "action_required")  # состояния источника в шапке, из-за которых отчет не «ok»
REPORT_WHY_MAX = 6


def _report_why(db: Session, client_id, got: dict) -> str:
    """Почему недели еще нет или она неполная: отставшие источники или первая неделя нового сайта (`from:дата`), у
    собранной сбой части (`part:имя`), источник без части дней (`search:incomplete`), без одного из чисел при полных
    днях (`goals:no_leads`) или со сбоем в «Здоровье сайта»
    (`sitemap:error`). Источники Google одним словом: их состояние поддержке не показываем (решение 110). Только коды,
    не больше REPORT_WHY_MAX: длинную строку echo-ctl не пропустит вместе со всей сводкой."""
    from echo_api import weekly_report as wr

    week = date.fromisoformat(got["week"])
    if got["reason"] in ("sources_incomplete", "not_built"):
        missing = wr.sources_complete(db, client_id, week + timedelta(days=6), wr._today())[1]
        return ",".join(sorted({"google" if k in wr.GOOGLE_SOURCES else _code(k) for k in missing})) or "-"
    if got["reason"] == "no_data_yet":  # сайт подключен позже начала недели: отчет начнется с названной недели
        first = wr.first_week(db, client_id)
        return "from:%s" % first.isoformat() if first is not None and first > week else "-"
    parts = {p.part: p.body or {} for p in db.scalars(select(WeeklyReportPart).where(
        WeeklyReportPart.client_id == client_id, WeeklyReportPart.week_start == week,
        WeeklyReportPart.part.in_(("header", "notes", "summary_yandex"))))}
    why = ["part:%s" % _code(name) for name in parts.get("header", {}).get("failed_parts") or []]
    built = {s.get("key"): s for s in parts.get("summary_yandex", {}).get("sources") or []}
    for key in parts.get("notes", {}).get("incomplete_sources") or []:
        src = built.get(key) or {}
        lost = ([_code(k) for k, v in src["week"]["values"].items() if v is None]
                if src.get("status") == "partial" and src.get("reason") in ("no_numbers", "leads_partial") else [])
        why += ["%s:no_%s" % (_code(key), k) for k in lost] or ["%s:incomplete" % _code(key)]
    why += ["%s:%s" % (_code(s.get("key")), s["status"]) for s in parts.get("header", {}).get("sources") or []
            if s.get("status") in REPORT_WHY]
    more = ["more:%d" % (len(why) - REPORT_WHY_MAX)] if len(why) > REPORT_WHY_MAX else []
    return ",".join(why[:REPORT_WHY_MAX] + more) or "-"


REPORT_YANDEX = frozenset({"monitoring_not_enabled", "days_not_final", "days_missing"})


def _report_yandex(db: Session, client_id, week: str) -> str:
    """Сумма Яндекса по статьям в отчете недели (Issue #2247), без чисел: ok, ok:preliminary, no_data:<причина>,
    `-` отчета или этой части нет."""
    body = db.scalar(select(WeeklyReportPart.body).where(
        WeeklyReportPart.client_id == client_id, WeeklyReportPart.week_start == date.fromisoformat(week),
        WeeklyReportPart.part == "articles"))
    got = (body or {}).get("yandex") or {}
    if got.get("status") == "ok":
        return "ok:preliminary" if got.get("preliminary") else "ok"
    return "no_data:%s" % _code(got.get("reason"), REPORT_YANDEX) if got else "-"


def _report(db: Session, client_id) -> dict:
    """Недельный отчет (Issue #719): итог последней полной недели без чисел: сборка отдельно от отправки в Telegram
    (sent=, Issue #722). Только коды из закрытых списков."""
    from echo_api import weekly_report

    got = weekly_report.status_of(db, client_id)
    return {"week": _date(got["week"]), "state": _code(got["report"], REPORT_STATES),
            "code": "-" if got["code"] is None else str(int(got["code"])) if str(got["code"]).isdigit() else "other",
            "reason": _code(got["reason"], REPORT_REASONS), "built": _date(got["built"]),
            "yandex": _report_yandex(db, client_id, got["week"]), "why": _report_why(db, client_id, got),
            "sent": _code(_report_sent(db, client_id), REPORT_SENT)}


MONTH_STATES = frozenset({"collecting", "delayed", "held", "later", "no_data"})


def _search_split(db: Session, client_id) -> str:
    """Переходы по названию компании отдельно (Issue #2055): собрано ли, по системам и периодам; без чисел."""
    from echo_api import search_split as split
    every = db.scalars(select(SearchSplit).where(SearchSplit.client_id == client_id)
                       .order_by(SearchSplit.system.desc(), SearchSplit.span.desc())).all()
    days = sum(len(r.span) == split.DAY_LEN for r in every)
    every = [r for r in every if len(r.span) != split.DAY_LEN]
    recent = sorted({r.span for r in every if r.span != split.LAST})[-2:]  # все месяцы за три года в строку не влезут
    rows = [r for r in every if r.span == split.LAST or r.span in recent]
    out = ["%s.%s=%s" % (_code(r.system), "last28" if r.span == split.LAST else _date(r.span + "-01")[:7],
                         "part" if r.status == "ok" and r.span != split.LAST and not split.whole_month(r)
                         else _code(r.reason or r.status)) for r in rows]
    return " ".join(out + ["yandex.days=%d" % days] * bool(days)) or "-"


def _month_report(db: Session, client_id) -> dict:
    """Месячный отчет (Issue #1315): последний собранный месяц и ближайший ожидаемый, только коды и даты."""
    from echo_api import monthly_report

    got = monthly_report.list_months(db, client_id)
    last = got["months"][0] if got["months"] else None
    return {"last": _date(last["month"] + "-01") if last else "-", "built": _date(last["built_at"]) if last else "-",
            "state": "-" if last is None else "late" if last["late"] else "ok",
            "next": _date(got["next"]["month"] + "-01"), "next_state": _code(got["next"]["state"], MONTH_STATES)}


def _report_sent(db: Session, client_id, today=None) -> str:
    """Код отправки текста отчета за последнюю полную неделю проекта по строкам notify_report_message (значений нет)."""
    from echo_api import weekly_report
    from echo_api.models import NotifyChat, NotifyReportMessage
    from echo_api.notify import bot as bot_mod
    from echo_api.notify.report import KIND

    week = weekly_report.last_complete_week(today or weekly_report._today())
    got = db.execute(select(NotifyReportMessage.status, NotifyReportMessage.error).where(
        NotifyReportMessage.client_id == client_id, NotifyReportMessage.period == "week",
        NotifyReportMessage.week_start == week)).all()
    if not got:
        ticked = db.scalar(select(func.count()).select_from(NotifyChat).where(
            NotifyChat.client_id == client_id, NotifyChat.status == "active", NotifyChat.kinds.contains([KIND])))
        return "no_chat" if not ticked else "-"
    states = {status for status, _ in got}
    if "sent" in states:
        return "ok"
    if states & {"pending", "sending"}:
        return "no_bot" if bot_mod.get_row(db) is None else "queued"
    for state in ("unknown", "failed"):
        if state in states:
            return state
    if ("cancelled", "expired") in set(got):
        return "expired"
    return "skipped" if "skipped" in states else "cancelled"


def _line(group: str, s: dict) -> str:
    head = "  %s/%s: status=%s reason=%s" % (group, s["key"], s["status"], s["reason"])
    if "attempt" not in s:
        return head
    values = "-" if s["values"] is None else "%d/%d" % (s["values"], s["total"])
    tail = " values=%s data=%s period=%s attempt=%s result=%s" % (
        values, s["data"], s["period"], s["attempt"], s["result"])
    if s["key"] == "sitemap":
        tail += " read=%s" % s["read"]
    if s["key"] == "goals":
        tail += " robots=%s leads=%s sources=%s unknown=%s ai_ads=%s" % (
            s["robots"], s["leads"], s.get("sources", "-"), s.get("unknown", "-"), s.get("ai_ads", "-"))
    return head + tail


def _pages_line(s: dict) -> str:
    """Признаки страниц сайта (решение 872) отдельной строкой: в строке metrika/goals они не помещались в предел
    echo-ctl (300 знаков) при длинных кодах сбоя."""
    keys = ("pages", "pagesum", "pageown", "pageblog", "pagenp", "pageoth", "pageseg", "pageblogby", "pagerows",
            "pvrows", "pvblog", "pvseg")
    return "  metrika/pages: " + " ".join("%s=%s" % (k, s.get(k, "-")) for k in keys)


def _page_days_line(s: dict) -> str:
    """Страницы по дням (Issue #760) своей строкой: в metrika/pages они не помещаются в тот же предел."""
    return "  metrika/page days: pagedays=%s pagedaysum=%s pagefound=%s humangaps=%s" % (
        s.get("pagedays", "-"), s.get("pagedaysum", "-"), s.get("pagefound", "-"), s.get("humangaps", "-"))


def final_line(db: Session) -> str:
    """Порог окончательности дня Яндекса и замер за последние прогоны (Issue #2069): возрасты, число дней и сайтов.
    confirmed: возраст, который подтвердили другие сайты; sites_unset: сайты без порога из-за своего пересмотра."""
    try:
        m = article_results.measured_final(db)
    except Exception as exc:  # noqa: BLE001 - сводка по клиентам важнее одной строки
        db.rollback()
        return "yandex final day: failed (%s)" % _code(type(exc).__name__.lower())
    return ("yandex final day: qa_threshold_unset=%d days=%s basis=%s runs=%d/%d revised_runs=%d revised_days=%d "
            "oldest=%s sites=%d confirmed=%s sites_unset=%d" % (
                m["days"] is None, m["days"] or "-", m["basis"], m["runs"], article_results.FINAL_RUNS,
                m["revised_runs"], m["revised_days"], "-" if m["max_age"] is None else m["max_age"], m["sites"],
                "-" if m["confirmed"] is None else m["confirmed"], m["sites_unset"]))


def render(views: list[dict], moment: datetime) -> list[str]:
    lines = ["numbers: schema=%d generated=%s clients=%d" % (SCHEMA, moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%MZ"),
                                                              len(views))]
    totals = {g: Counter() for g, _ in GROUPS}
    for v in views:
        if "error" in v:  # сбой сборки одного клиента: только имя класса исключения, без текста
            lines.append("client %d: summary failed (%s)" % (v["n"], _code(v["error"].lower())))
            continue
        sel = v["selected"]
        lines.append("client %d internal=%s site=%s selected: counter=%s webmaster=%s gsc=%s ga4=%s "
                     "wm_state=%s" % (v["n"], v["internal"], v["site"], sel["metrika_counter"],
                                      sel["webmaster_host"], sel["gsc_site"], sel["ga4_property"], v["wm_state"]))
        y, g = v["yandex"], v["google"]
        lines.append("  connection yandex: status=%s reason=%s check=%s checked=%s" % (
            y["status"], y["reason"], y["check"], y["checked"]))
        lines.append("  connection google: status=%s reason=%s check=%s checked=%s scope_gsc=%s scope_ga4=%s" % (
            g["status"], g["reason"], g["check"], g["checked"], g["gsc"], g["ga4"]))
        p = v["publish"]
        lines.append("  publish: engine=%s place=%s state=%s kind=%s reason=%s fix=%s handoff=%s repo=%s format=%s" % (
            p["engine"], p["place"], p["state"], p["kind"], p["reason"], p["fix"], p["handoff"], p["repo"],
            p["format"]))
        lines.append("  channels: " + v["channels"])
        m = v["members"]
        lines.append("  members: total=%d owners=%d email=%d yandex=%d staff=%d" % (
            m["total"], m["owners"], m["email"], m["yandex"], m["staff"]))
        r = v["report"]
        lines.append("  report: week=%s status=%s code=%s reason=%s built=%s sent=%s yandex=%s why=%s" % (
            r["week"], r["state"], r["code"], r["reason"], r["built"], r["sent"], r["yandex"],
            r["why"]))
        lines.append("  search split: " + v["search_split"])
        mr = v["month_report"]
        lines.append("  month report: last=%s status=%s built=%s next=%s next_status=%s" % (
            mr["last"], mr["state"], mr["built"], mr["next"], mr["next_state"]))
        for group, sources in v["groups"]:
            for s in sources:
                lines.append(_line(group, s))
                if group == "metrika" and s["key"] == "goals":
                    lines.append(_pages_line(s))
                    lines.append(_page_days_line(s))
            totals[group][sources[0]["status"]] += 1  # итог группы по ее основному источнику (первому в списке)
        for d in v.get("days", []):
            extra = "" if "empty" not in d else " empty90=%s since=%s chart90=%s" % (d["empty"], d["since"],
                                                                                 d.get("chart", "-"))
            lines.append("  days %s: p28=%s p90=%s missing90=%s%s" % (d["key"], d.get("p28", "-"), d.get("p90", "-"),
                                                                    d.get("missing", "-"), extra))
        if v.get("analysis"):
            lines.append("  analysis: " + " ".join("%s=%s/%s" % a for a in v["analysis"]))
        for f in v.get("fresh", []):
            lines.append("  fresh %s: status=%s reason=%s days=%s today=%s fetched=%s last_error=%s" % (
                f["key"], f["status"], f["reason"], f["days"], f["today"], f["fetched"], f["last_error"]))
        c = v.get("cycle")
        if c is not None and "error" in c:
            lines.append("  cycle: failed (%s)" % c["error"])
        elif c is not None:
            # несколько строк: ни одна не подходит к пределу 300 знаков ops/echo-ctl (приемка PR 950, Д1)
            lines.append("  cycle: service=%s package=%s cap=%s per_month=%s brief=%s pages=%s index=%s topics=%s "
                              "review_left=%d plan=%s ymyl_left=%d handoff=%s" % (
                                  c["service"], c["package"], c["cap"], c["per_month"], c["brief"], c["pages"],
                                  c["index"], c["topics"], c["review_left"], c["plan"], c["ymyl_left"],
                                  c["handoff"]))
            lines.append("  cycle articles: %s" % c["articles"])
            lines.append("  cycle pubs: %s" % c["pubs"])
            lines.append("  cycle blocked: %s" % c["blocked"])
        a = v.get("auto")
        if a is not None and "error" in a:
            lines.append("  cycle auto: failed (%s)" % a["error"])
        elif a is not None and "external" in a:
            lines.append("  cycle auto: external")
        elif a is not None:
            lines.append("  cycle auto: mode=%s hold=%s ready=%d client=%d new=%s" % (
                a["mode"], a["hold"], a["ready"], a["client"], a["new"]))
        b = v.get("brief")
        if b is not None and "error" in b:
            lines.append("  brief: failed (%s)" % b["error"])
        elif b is not None:
            lines.append("  brief: approval=%s approved=%s saved=%s exported=%s plan_approved=%s" % (
                b["approval"], b["approved"], b["saved"], b["exported"], b["plan_approved"]))
        co = v.get("company")
        if co is not None and "error" in co:
            lines.append("  company: failed (%s)" % co["error"])
        elif co is not None:
            lines.append(_fit("  company: draft=%s missing=%s run=%s/%s pages=%s facts=%s rules=%d opened=%s "
                              "confirmed=%s site=%s" % (
                                  co["draft"], co["missing"], co["run"], co["reason"], co["pages"], co["facts"],
                                  co["rules"], co["opened"], co["confirmed"], co["site"])))
        if v.get("baseline"):
            lines.append("  baseline: state=%s" % v["baseline"])
        gd = v.get("google_data")
        if gd is not None and "error" in gd:
            lines.append("  google data: failed (%s)" % gd["error"])
        elif gd is not None:
            lines.append("  google data: via=%s since=%s strategies=%s rows=%s baseline=%d" % (
                gd["via"], gd["since"], gd["strategies"], gd["rows"], gd["baseline"]))
        pw = v.get("page_watch")
        if pw is not None and "error" in pw:
            lines.append("  page watch: failed (%s)" % pw["error"])
        elif pw is not None:
            lines.append("  page watch: state=%s run=%s status=%s why=%s google=%s yandex=%s site=%s check=%s "
                         "check_why=%s" % (pw["state"], pw["run"], pw["status"], pw["why"], pw["google"], pw["yandex"],
                                           pw["site"], pw["check"], pw["check_why"]))
        if v.get("page_lift"):
            lines.append("  page lift: " + v["page_lift"])
        rec = v.get("recrawl")
        if rec is not None:  # просьбы Яндексу обойти страницу (Issue #2053): сколько принято и сколько из них в поиске
            lines.append("  yandex recrawl: accepted=%d in_search=%d refused=%d last=%s at=%s" % (
                rec["accepted"], rec["in_search"], rec["refused"], _code(rec["last"]), _moment(rec["at"])))
        yp = v.get("yandex_pages")
        if yp is not None and "error" in yp:
            lines.append("  yandex pages: failed (%s)" % yp["error"])
        elif yp is not None:
            lines.append("  yandex pages: read=%s truncated=%s total=%d removed=%d" % (
                yp["read"], yp["truncated"], yp["total"], yp["removed"]))
            lines += ["  yandex page: event=%s why=%s counted=%s at=%s seen=%s http=%s path=%s" % (
                r["event"], r["why"], r["counted"], r["at"], r["seen"], r["http"], r["path"]) for r in yp["rows"]]
    lines.append("totals (first source of each group: goals, indexing, google_search, google_traffic, speed):")
    for group, _ in GROUPS:
        lines.append("  %s: %s" % (group, " ".join("%s=%d" % kv for kv in sorted(totals[group].items())) or "-"))
    return [_fit(line) for line in lines]


def in_order(db: Session) -> list[Client]:
    """Клиенты в порядке номеров `client N`: по номеру недельный отчет выбирает клиента для пересборки (Issue #747)."""
    return list(db.scalars(select(Client).order_by(Client.created_at, Client.id)))


def collect(db: Session) -> list[dict]:
    clients = in_order(db)
    views = []
    for number, client in enumerate(clients, 1):
        try:
            views.append(client_view(db, number, client))
        except Exception as exc:  # noqa: BLE001 - один клиент не должен скрыть остальных; текст ошибки наружу не идет
            db.rollback()
            views.append({"n": number, "error": type(exc).__name__})
    # метка по сайту, а владение сайтом не подтверждено: два клиента с одним сайтом помечаются `dup`, чтобы по строке
    # нельзя было принять чужого клиента за внутреннего
    labels = Counter(v["internal"] for v in views if "error" not in v and v["internal"] != "no")
    for v in views:
        if "error" not in v and labels[v["internal"]] > 1:
            v["internal"] = "dup"
    return views


def run(engine=None) -> list[str]:
    """Только чтение. Сессия привязана к ОДНОМУ соединению (Session(bind=conn)), и режим READ ONLY стоит именно на нем:
    commit и rollback сессии, в том числе внутри `site_health.build`, соединение не меняют (с пулом сессия после
    commit брала бы другое соединение, и чтение шло бы не в режиме READ ONLY). После работы режим снимается на том
    же соединении, чтобы оно не вернулось в пул закрытым для записи."""
    own = engine is None
    engine = get_engine() if own else engine
    try:
        with engine.connect() as conn:
            conn.execute(text("SET SESSION default_transaction_read_only = on"))
            conn.commit()
            try:
                with Session(bind=conn, expire_on_commit=False) as db:
                    lines = render(collect(db), now())
                    return [*lines, final_line(db), job_health.summary(db, now())]
            finally:
                conn.rollback()
                conn.execute(text("RESET default_transaction_read_only"))
                conn.commit()
    finally:
        if own:
            engine.dispose()


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv:
        print("использование: python -m echo_api.numbers_summary", file=sys.stderr)
        return 2
    lines = run()
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())
