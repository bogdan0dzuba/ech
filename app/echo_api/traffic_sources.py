"""Визиты и заявки по источнику визита (Issue #613, B14.17, решение 149): вкладка «Источники и заявки».

Что считается (решение 134, дополнение владельца 16.12.2026 15:23 МСК; docs/AI-VISIBILITY.md, раздел 4):
- визиты без роботов (фильтр Issue #606) и заявки (достижения только тех целей, которые клиент отметил заявками,
  `lead_goals.chosen`, Issue #603) по источнику визита: поиск Яндекса, поиск Google, другие поисковые системы,
  нейросети, реклама, прямые заходы, ссылки и соцсети, прочее;
- источник это источник самого визита (модель «последний переход», `ym:s:lastTrafficSource`): у визита ровно один
  источник, поэтому заявка попадает ровно в одну группу, и сумма групп равна итогу (проверяется на каждом сборе);
- нейросети: визит, у которого адрес ссылающейся страницы (`ym:s:referer`) на домене из версионированного списка
  AI_DOMAINS; переход без ссылающегося домена (ответ без ссылки, копирование адреса) в нейросети не засчитывается и
  остается прямым заходом; Алиса внутри поиска Яндекса приходит как поиск Яндекса;
- поисковая система определяется по домену ссылающейся страницы перехода из поиска; переход из поиска без узнаваемого
  домена идет в «другие поисковые системы» и считается в служебный счетчик для живой сверки.

Хранение (site_traffic_day): только агрегаты по дням (день, группа, система ИИ, визиты, заявки), без адресов страниц и
данных посетителей. Каждый сбор переписывает последние REFRESH_DAYS дней (поздние данные Метрики), первый сбор, смена
счетчика или набора целей-заявок переписывает BACKFILL_DAYS дней из истории Метрики: так сразу есть окна 28 и 90 дней
и прежние окна целиком для сравнения. Отчет принимается только полным: без выборки, сумма строк основы (день и
источник визита) равна итогу отчета, строки со ссылающейся страницей не превышают основу (визиты без нее это остаток
основы), не больше MAX_PAGES страниц на отчет; иначе дни не трогаются, а сбор записывается сбоем (прежние числа
остаются).

Чтение (`report`): окно 28 или 90 дней, заканчивающееся последним собранным днем, и прежнее окно той же длины целиком
(окна не пересекаются). День без итоговой строки = окно неполное: числа окна null с причиной, ни нуля, ни частичной
суммы. Заявки окна показываются, только если все дни посчитаны по нынешнему набору целей.

Ограничения, которые экран обязан подписать: заявки разреза считаются по визитам без роботов, поэтому их сумма может
быть меньше числа заявок «Здоровья сайта» (оно без фильтра роботов, решение 138); одно обращение, которое засчитывают
две отмеченные цели, это две заявки (как в решении 138). Значения в журнал не пишутся (решение 110).
"""
import logging
import re
import sys
from collections import defaultdict
from datetime import date, datetime, timedelta

from sqlalchemy import case, delete, func, select
from sqlalchemy import exc as sa_exc
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from echo_api import connections as conns
from echo_api import lead_goals
from echo_api import site_health as sh
from echo_api.collect_budget import ClientTimeout
from echo_api.models import Site, SiteTrafficDay, SiteTrafficState, now
from echo_api.yandex_api import METRIKA_NO_ROBOTS, METRIKA_TABLE_LIMIT, ApiError

log = logging.getLogger("echo_api.traffic_sources")

REFRESH_DAYS = 7  # ежедневный сбор переписывает неделю: поздние данные и переразметка роботов Метрикой
BACKFILL_DAYS = 182  # первый сбор: 26 недель, хватает на окно 90 дней и прежнее окно 90 дней целиком
MAX_PAGES = 10  # страниц отчета за сбор (до 100 тысяч строк); больше = отчет неполный, сбор записывается сбоем
WINDOWS = (28, 90)  # окна вкладки; «с начала работы» после даты начала услуги (#601, #643)
# ссылающаяся страница ПЕРВАЯ: include_undefined действует только на первую группировку, а пустой бывает именно она
# (прямой заход без ссылающейся страницы); дата и источник визита у визита определены всегда (Issue #759)
DIMENSIONS = ["ym:s:referer", "ym:s:date", "ym:s:lastTrafficSource"]
BASE_DIMENSIONS = ["ym:s:date", "ym:s:lastTrafficSource"]  # основа: обе группировки у визита определены всегда
# Подробность сбоя сбора (Issue #759): закрытый список кодов без значений, адресов и текстов (решение 110). Пишется
# в site_traffic_state.error после основного кода через двоеточие («bad_response:totals_less»), вкладка и API видят
# только основной код (`unpack`), `echo-ctl numbers` и счетчики token-health-run показывают подробность. Кодов нет в
# ERROR_CODES, поэтому основной код и подробность не путаются.
SOURCE_DETAILS = ("fraction", "too_many_rows", "sampled", "no_totals", "bad_day", "day_out_of_range", "no_visits",
                  "negative", "totals_less", "totals_more", "referer_exceeds",
                  "duplicate_row")  # SourceError: отчет нельзя принять
# ответ Метрики: 400, иная ошибка 4xx, форма ответа; без цифр: ключи счетчика token-health-run только из a-z и _
API_DETAILS = ("http_bad_request", "http_other", "shape")
OUR_DETAILS = ("bad_metric", "bad_dimension", "bad_page", "bad_period", "bad_filter", "bad_counter")  # наш запрос
EXC_DETAILS = ("db_integrity", "db_data", "db_other", "internal")  # наша ошибка при записи или разборе
DETAILS = frozenset(SOURCE_DETAILS + API_DETAILS + OUR_DETAILS + EXC_DETAILS)
FRESH_DAYS = 3  # сбор раз в сутки (token_health), запас на выходные, как у источника goals

# группы источников в порядке показа; total это итог дня (служебная строка, по ней видно, что день собран)
BUCKETS = ("search_yandex", "search_google", "search_other", "ai", "ads", "direct", "links", "other")
LABELS = {
    "search_yandex": "Поиск Яндекса",
    "search_google": "Поиск Google",
    "search_other": "Другие поисковые системы",
    "ai": "Нейросети (переход по ссылке из ответа)",
    "ads": "Реклама",
    "direct": "Прямые заходы",
    "links": "Ссылки и соцсети",
    "other": "Прочее (рассылки, внутренние переходы, не определено)",
}
# источник визита Метрики (id группировки lastTrafficSource, по справочнику TrafficSource) -> группа
TRAFFIC_SOURCES = {
    "organic": "search", "ad": "ads", "direct": "direct",
    "referral": "links", "social": "links", "messenger": "links", "recommend": "links",
    "email": "other", "internal": "other", "saved": "other", "qrcode": "other", "undefined": "other",
}
NOT_AI = frozenset({"ad", "internal"})  # рекламный переход с сайта ИИ остается рекламой

# Версионированный список доменов нейросетей (docs/AI-VISIBILITY.md, раздел 4; основа: список ai_referrers движка
# кейса Лиды без kagi.com (это прежде всего поисковая система) плюс giga.chat, grok.com, chat.mistral.ai). Домен
# совпадает сам или поддоменом. Меняя список, менять и AI_DOMAINS_VERSION: дни, собранные по прежнему списку, не
# пересчитываются, версия видна в ответе и в сводке.
AI_DOMAINS_VERSION = "2026-12-16"
AI_DOMAINS = {
    "chatgpt.com": "chatgpt", "chat.openai.com": "chatgpt",
    "perplexity.ai": "perplexity",
    "gemini.google.com": "gemini",
    "claude.ai": "claude",
    "copilot.microsoft.com": "copilot",
    "alice.yandex.ru": "alice",
    "deepseek.com": "deepseek",
    "giga.chat": "gigachat", "gigachat.ru": "gigachat",
    "grok.com": "grok",
    "you.com": "other_ai", "phind.com": "other_ai", "duck.ai": "other_ai", "chat.mistral.ai": "other_ai",
}
AI_SYSTEMS = ("chatgpt", "perplexity", "gemini", "claude", "copilot", "alice", "deepseek", "gigachat", "grok",
              "other_ai")
AI_LABELS = {
    "chatgpt": "ChatGPT", "perplexity": "Perplexity", "gemini": "Gemini", "claude": "Claude",
    "copilot": "Copilot", "alice": "Алиса (отдельное приложение)", "deepseek": "DeepSeek", "gigachat": "GigaChat",
    "grok": "Grok", "other_ai": "Другие нейросети",
}
NOTES = (
    "Источник визита определяет Метрика по последнему переходу: у каждого визита один источник, заявка учтена один "
    "раз. Визиты и заявки без роботов.",
    "Нейросети: только переходы по ссылке из ответа, у которых видно, с какого сайта пришел человек. Переход без "
    "ссылающегося сайта Метрика считает прямым заходом. Алиса в поиске Яндекса входит в поиск Яндекса.",
    "Заявки здесь посчитаны без роботов, поэтому их сумма может быть меньше числа заявок в «Здоровье сайта».",
    "Заявка это достижение отмеченной цели: если одно обращение засчитали две отмеченные цели, это две заявки. «Один "
    "раз» значит, что заявка относится к одному источнику визита.",
)
_HOST = re.compile(r"^[a-z][a-z0-9+.-]*://([^/?#]+)", re.I)
_DAY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


def pack(code: str, detail: str | None) -> str:
    """Значение site_traffic_state.error: основной код из ERROR_CODES (иной это «error») и подробность из DETAILS."""
    code = code if code in sh.ERROR_CODES else "error"
    packed = code if detail not in DETAILS else "%s:%s" % (code, detail)
    return packed if len(packed) <= 32 else code  # колонка String(32): длинная пара теряет подробность, а не запись


def unpack(stored: str | None) -> tuple[str | None, str | None]:
    """(основной код, подробность) из записанного значения; неизвестное становится «error» без подробности."""
    if stored is None:
        return None, None
    code, _, detail = stored.partition(":")
    code = code if code in sh.ERROR_CODES else "error"
    return code, (detail if detail in DETAILS else None)


class SourceError(RuntimeError):
    """Отчет нельзя принять (выборка, расхождение с итогом, слишком много строк, непонятная дата): код bad_response."""


class ReportError(ValueError):
    """Неверный запрос вкладки (окно): маршрут отвечает 422."""


def referer_host(url: str | None) -> str | None:
    """Домен ссылающейся страницы в нижнем регистре, без порта, учетных данных и точки на конце; None, если адреса нет
    или он не похож на адрес страницы."""
    if not url:
        return None
    m = _HOST.match(url.strip())
    if not m:
        return None
    host = m.group(1).rsplit("@", 1)[-1].split(":", 1)[0].strip().rstrip(".").lower()
    return host or None


def _matches(host: str, domain: str) -> bool:
    return host == domain or host.endswith("." + domain)


def ai_system(host: str | None) -> str | None:
    if not host:
        return None
    for domain, system in AI_DOMAINS.items():
        if _matches(host, domain):
            return system
    return None


def search_engine(host: str | None) -> str:
    """Группа перехода из поиска по домену ссылающейся страницы: Яндекс, Google или другая система."""
    if host:
        labels = host.split(".")
        if "yandex" in labels or _matches(host, "ya.ru"):
            return "search_yandex"
        if "google" in labels:
            return "search_google"
    return "search_other"


def classify(source_id: str | None, referer: str | None) -> tuple[str, str, str | None]:
    """(группа, система ИИ или пустая строка, признак для служебных счетчиков: unknown_source, unknown_engine, ai_ad,
    None). unknown_engine только у перехода из поиска без ссылающегося домена (Bing, Mail.ru и другие узнаваемые
    системы признаком не считаются, иначе он горел бы у любого сайта). ai_ad: рекламный переход с домена нейросети
    (ChatGPT ставит в ссылки utm_source=chatgpt.com; если Метрика относит такие визиты к рекламе, нейросеть ушла бы в
    «Рекламу» незаметно): правило не меняется, признак показывает это на живой сверке."""
    host = referer_host(referer)
    system = ai_system(host)
    if system is not None and source_id not in NOT_AI:
        return "ai", system, None
    kind = TRAFFIC_SOURCES.get(source_id or "")
    if kind is None:
        return "other", "", "unknown_source"
    if kind == "search":
        bucket = search_engine(host)
        return bucket, "", "unknown_engine" if host is None else None
    return kind, "", "ai_ad" if source_id == "ad" and system is not None else None


# ---- сбор -------------------------------------------------------------------------------------------------------


def _int(value) -> int:
    """Число отчета в целое (Метрика отдает визиты и достижения как 12.0); дробное это непонятный ответ. None у
    достижений цели в строке с визитами это ноль достижений (так же он считается и в итоге отчета, расхождение строк
    с итогом это проверяет); строка без визитов отвергается раньше."""
    if value is None:
        return 0
    if isinstance(value, float):
        if value != int(value):
            raise SourceError("fraction")
        value = int(value)
    return value


def _read(api, token: str, counter: int, dims: list, metrics: list, first: date, last: date, days: dict,
          check) -> tuple[list, list | None]:
    """Все страницы одного отчета с группировками dims (referer, date, source по DIMENSIONS или date, source по
    BASE_DIMENSIONS). Возвращает (строки (день, источник, ссылающаяся страница или None, значения), итог отчета).
    Выборка, непонятный день и число отклоняются как SourceError; сверка суммы строк с итогом на вызывающем."""
    rows, totals, seen = [], None, set()
    offset, page = 1, 0
    while True:
        page += 1
        if page > MAX_PAGES:
            raise SourceError("too_many_rows")
        check()
        got = api.metrika_table(token, counter, dims, metrics, first, last, filters=METRIKA_NO_ROBOTS,
                                offset=offset, limit=METRIKA_TABLE_LIMIT, sort=True)
        if got["sampled"]:
            raise SourceError("sampled")  # числа по выборке не выдаем за точные
        if page == 1:
            totals = got["totals"]
        for r in got["rows"]:
            if dims == DIMENSIONS:
                referer, when, source = r["dims"]  # порядок как в DIMENSIONS
                ref = referer["name"] or referer["id"]
            else:
                when, source = r["dims"]
                ref = None
            text = when["name"] or when["id"] or ""
            if not _DAY.fullmatch(text):
                raise SourceError("bad_day")
            day = date.fromisoformat(text)
            if day not in days:
                raise SourceError("day_out_of_range")
            if r["values"][0] is None:
                raise SourceError("no_visits")  # строка без числа визитов: ответ непонятен
            values = [_int(v) for v in r["values"]]
            if any(v < 0 for v in values):
                raise SourceError("negative")
            key = (day, source["id"], ref)
            if key in seen:
                raise SourceError("duplicate_row")  # строка пришла дважды (граница страниц): остаток был бы неверен
            seen.add(key)
            rows.append((day, source["id"], ref, values))
        offset += len(got["rows"])
        if not got["rows"] or offset > got["total_rows"]:
            break
    return rows, totals


def fetch(api, token: str, counter: int, first: date, last: date, lead_ids=(), budget=None) -> dict:
    """Дни first..last по группам. Возвращает {"days": {день: {(группа, система): [визиты, заявки]}}, "leads": есть ли
    заявки, "unknown_sources", "unknown_engines"}. lead_ids: цели-заявки, по которым сборщик уже посчитал итог (все
    есть в счетчике); пусто = заявок нет. Сбой Яндекса поднимается как ApiError, неполный отчет как SourceError.

    Два отчета (Issue #759: единый отчет с группировкой по ссылающейся странице у Лиды не сходился с итогом даже с
    `include_undefined`, причина не установлена, подозрение: Метрика не отдает строки с пустой ссылающейся страницей):
    основа по дню и источнику визита (обе группировки определены всегда), ее сумма обязана совпасть с итогом отчета;
    отчет со ссылающейся страницей раскладывает основу, а визиты без страницы это остаток основы за вычетом строк со
    страницей. Строк со страницей больше, чем в основе, быть не может (referer_exceeds). Направление расхождения основы
    видно в коде (totals_less: строки потерялись, totals_more: задвоились).

    Ограничение (решения 788, 792): остаток основы это визиты «без страницы» только по допущению. Живой сбор у Лиды и
    Echo AI 17.12.2026 дал остаток и в `referral`; его причина НЕ установлена (визит без страницы или строка, которую
    отчет со страницей потерял), поэтому остаток принимается в любом источнике, а не сбоем. Сигналы без чисел в
    "rest" и "rest_big" (печатаются счетчиками rest_<источник> и rest_big_<источник> в `token-health-run`):
    rest_<источник> горит у клиента, у которого остаток вообще есть (у `referral` по живым данным всегда), поэтому
    потерю строки нейросети в `referral` он не показывает; rest_big_<источник> горит, когда остаток не меньше половины
    визитов источника за окно. Занижение нейросетей в `referral` меньше этого порога не обнаруживается совсем. Дубль
    строки отчета (граница страниц) это сбой duplicate_row."""
    check = budget.check if budget is not None else (lambda: None)
    ids = lead_goals.normalize(list(lead_ids)) or []
    metrics = ["ym:s:visits"] + ["ym:s:goal%dreaches" % i for i in ids]
    days = {first + timedelta(days=i): defaultdict(lambda: [0, 0]) for i in range((last - first).days + 1)}
    unknown = {"unknown_source": 0, "unknown_engine": 0, "ai_ad": 0}
    base, totals = _read(api, token, counter, BASE_DIMENSIONS, metrics, first, last, days, check)
    if totals is None or totals[0] is None:
        raise SourceError("no_totals")  # без итога отчета потерю строк не проверить
    sums = [sum(v[i] for *_, v in base) for i in range(len(metrics))]
    want = [_int(v) for v in totals]
    if sums != want:  # строки основы потерялись или задвоились: отчет неполный, а в какую сторону, видно в коде
        raise SourceError("totals_more" if any(s > w for s, w in zip(sums, want, strict=True)) else "totals_less")
    left = defaultdict(lambda: [0] * len(metrics))  # остаток основы по (день, источник) без строк со страницей
    for day, source, _, values in base:
        for i, v in enumerate(values):
            left[(day, source)][i] += v
    pages, _ = _read(api, token, counter, DIMENSIONS, metrics, first, last, days, check)
    rows = []
    for day, source, ref, values in pages:
        for i, v in enumerate(values):
            left[(day, source)][i] -= v
        rows.append((day, source, ref, values))
    if any(v < 0 for rest in left.values() for v in rest):
        raise SourceError("referer_exceeds")  # со страницей визитов больше, чем всего: отчеты не согласуются
    rest_sources, rest_visits, base_visits = set(), defaultdict(int), defaultdict(int)
    for day, source, _, values in base:
        base_visits[source if source in TRAFFIC_SOURCES else "unknown"] += values[0]
    for (day, source), rest in left.items():
        if any(rest):
            rows.append((day, source, None, rest))
            name = source if source in TRAFFIC_SOURCES else "unknown"
            rest_sources.add(name)
            rest_visits[name] += rest[0]
    # остаток не меньше половины визитов источника за окно: «без страницы» стало правилом, а не исключением
    rest_big = sorted(s for s, n in rest_visits.items() if n * 2 >= base_visits[s] > 0)
    for day, source, ref, values in rows:
        bucket, system, flag = classify(source, ref)
        if flag:
            unknown[flag] += 1
        cell = days[day][(bucket, system)]
        cell[0] += values[0]
        cell[1] += sum(values[1:])
    return {"days": days, "leads": bool(ids), "unknown_sources": unknown["unknown_source"],
            "unknown_engines": unknown["unknown_engine"], "ai_ads": unknown["ai_ad"], "rest": sorted(rest_sources),
            "rest_big": rest_big}


def plan(db: Session, client_id, subject: str, last: date, fp: int | None) -> date:
    """Первый день сбора: обычно REFRESH_DAYS до last, но BACKFILL_DAYS, если в этом диапазоне есть несобранные дни
    нынешнего счетчика или дни, посчитанные по другому набору целей (заявки другого набора не показываются)."""
    first = last - timedelta(days=BACKFILL_DAYS - 1)
    stored = db.execute(select(SiteTrafficDay.day, SiteTrafficDay.leads_set).where(
        SiteTrafficDay.client_id == client_id, SiteTrafficDay.subject == subject, SiteTrafficDay.bucket == "total",
        SiteTrafficDay.day >= first, SiteTrafficDay.day <= last)).all()
    complete = len(stored) == BACKFILL_DAYS and all(s == fp for _, s in stored)
    return last - timedelta(days=REFRESH_DAYS - 1) if complete else first


def save(db: Session, client_id, subject: str, first: date, last: date, got: dict, fp: int | None,
         started: datetime) -> None:
    """Переписать дни first..last одним переходом (читатель видит либо прежние, либо новые дни), стереть строки
    прежнего счетчика и строки старше срока хранения, записать удачный сбор. Транзакцию фиксирует вызывающий."""
    stamp = now()
    db.execute(delete(SiteTrafficDay).where(SiteTrafficDay.client_id == client_id,
                                            (SiteTrafficDay.subject != subject)
                                            | (SiteTrafficDay.day.between(first, last))
                                            | (SiteTrafficDay.day < last - timedelta(days=sh.HISTORY_DAYS))))
    rows = []
    for day, cells in got["days"].items():
        total_visits = sum(v for v, _ in cells.values())
        total_leads = sum(lv for _, lv in cells.values())
        leads = got["leads"]
        rows.append({"bucket": "total", "system": "", "day": day, "visits": total_visits,
                     "leads": total_leads if leads else None})
        for (bucket, system), (visits, lead_count) in cells.items():
            if visits == 0 and lead_count == 0:
                continue
            rows.append({"bucket": bucket, "system": system, "day": day, "visits": visits,
                         "leads": lead_count if leads else None})
    for r in rows:
        r.update(client_id=client_id, subject=subject, fetched_at=stamp,
                 leads_set=fp if r["leads"] is not None else None)
    if rows:
        db.execute(insert(SiteTrafficDay), rows)
    state = {"subject": subject, "status": "ok", "error": None, "attempted_at": started, "fetched_at": stamp,
             "day_from": first, "day_to": last, "unknown_sources": got["unknown_sources"],
             "unknown_engines": got["unknown_engines"], "ai_ads": got["ai_ads"], "domains_version": AI_DOMAINS_VERSION}
    db.execute(insert(SiteTrafficState).values(client_id=client_id, **state).on_conflict_do_update(
        index_elements=[SiteTrafficState.client_id], set_=state))


def save_error(db: Session, client_id, subject: str, code: str, started: datetime, detail: str | None = None) -> None:
    """Сбор не удался: дни остаются, состояние получает код из закрытого списка (иное становится «error») и, если есть,
    подробность из DETAILS (`pack`). Дата удачного сбора остается, если счетчик тот же. Транзакцию фиксирует
    вызывающий."""
    same = SiteTrafficState.subject == subject
    values = {"subject": subject, "status": "error", "error": pack(code, detail), "attempted_at": started}
    db.execute(insert(SiteTrafficState).values(client_id=client_id, **values).on_conflict_do_update(
        index_elements=[SiteTrafficState.client_id],
        # счетчик сменился: дата и диапазон прежнего удачного сбора к нынешнему счетчику не относятся
        set_=dict(values, **{c: case((same, getattr(SiteTrafficState, c)), else_=None)
                             for c in ("fetched_at", "day_from", "day_to")})))


def _exception_detail(e: BaseException) -> str:
    """Подробность нашей ошибки по классу, без текста (текст исключения может нести значения)."""
    if isinstance(e, sa_exc.IntegrityError):
        return "db_integrity"
    if isinstance(e, sa_exc.DataError):
        return "db_data"
    if isinstance(e, sa_exc.SQLAlchemyError):
        return "db_other"
    return "internal"


def refresh(db: Session, api, token: str, client_id, counter: int, last: date, lead_ids, started: datetime,
            budget=None) -> tuple[str, str | None, list, list]:
    """Собрать разрезы клиента после удачного сбора итогов Метрики (тот же токен, блокировка и предел времени).
    Исход: ("ok", None, источники с остатком, из них с остатком от половины визитов) или (код сбоя, подробность или
    None, [], []); код записан в
    site_traffic_state. Сбой здесь не меняет
    итоги источника goals. Основной код «error» это наша ошибка (наш запрос или код), остальные сообщает Яндекс или
    отчет, который нельзя принять; подробность нужна только для живой диагностики (Issue #759)."""
    subject = str(counter)
    fp = lead_goals.fingerprint(list(lead_ids)) if lead_ids else None
    first = plan(db, client_id, subject, last, fp)
    db.rollback()  # на время запросов к Яндексу транзакции нет
    detail = None
    try:
        got = fetch(api, token, counter, first, last, lead_ids, budget)
        save(db, client_id, subject, first, last, got, fp, started)
        db.commit()
        return "ok", None, got["rest"], got["rest_big"]
    except ApiError as e:
        # сбои Яндекса из закрытого списка; наши (bad_metric, bad_dimension, bad_page, bad_period, bad_filter,
        # bad_counter) это error: сборщик поднимет sources_error
        code = {"unavailable": "yandex_unavailable"}.get(e.code, e.code)
        code = code if code in sh.ERROR_CODES else "error"
        detail = e.detail if e.detail in DETAILS else (e.code if e.code in OUR_DETAILS else None)
    except SourceError as e:
        log.info("разрезы метрики клиента %s: отчет не принят (%s)", client_id, e)
        code = "bad_response"
        detail = str(e) if str(e) in SOURCE_DETAILS else None
    except ClientTimeout:
        log.warning("разрезы метрики клиента %s: не уложились в предел времени", client_id)
        code = "timeout"
    except Exception as e:  # noqa: BLE001 - наша ошибка: итоги goals уже записаны, их не трогаем
        log.error("разрезы метрики клиента %s: ошибка %s", client_id, type(e).__name__)
        code = "error"
        detail = _exception_detail(e)
    db.rollback()
    try:
        save_error(db, client_id, subject, code, started, detail)
        db.commit()
    except Exception as e:  # noqa: BLE001 - запись сбоя не должна ронять сбор остальных клиентов
        db.rollback()
        log.error("разрезы метрики клиента %s: сбой не записан (%s)", client_id, type(e).__name__)
    return code, detail, [], []


# ---- чтение для вкладки ----------------------------------------------------------------------------------------


def _change(cur, prev) -> dict:
    if cur is None or prev is None:
        return {"delta": None, "pct": None}
    return {"delta": cur - prev, "pct": round((cur - prev) * 100 / prev, 1) if prev > 0 else None}


def _window(rows_by_day: dict, first: date, last: date, fp: int | None) -> dict | None:
    """Суммы окна по группам или None, если в окне есть несобранный день. Заявки: None, если цели не выбраны или
    хоть один день посчитан не по нынешнему набору (или без заявок)."""
    days = [first + timedelta(days=i) for i in range((last - first).days + 1)]
    if any(d not in rows_by_day for d in days):
        return None
    leads_ok = fp is not None and all(rows_by_day[d]["total"]["leads"] is not None
                                      and rows_by_day[d]["total"]["leads_set"] == fp for d in days)
    sums = defaultdict(lambda: [0, 0])
    for d in days:
        for key, r in rows_by_day[d].items():
            sums[key][0] += r["visits"]
            sums[key][1] += r["leads"] or 0
    return {"cells": {k: (v[0], v[1] if leads_ok else None) for k, v in sums.items()}, "leads_ok": leads_ok}


def _line(key: str, label: str, cur: dict, prev: dict | None) -> dict:
    visits, leads = cur["cells"].get(key, (0, 0 if cur["leads_ok"] else None))
    out = {"key": key, "label": label, "visits": visits, "leads": leads if cur["leads_ok"] else None,
           "previous": None, "change": None}
    if prev is not None:
        pv, pl = prev["cells"].get(key, (0, 0 if prev["leads_ok"] else None))
        pl = pl if prev["leads_ok"] else None
        out["previous"] = {"visits": pv, "leads": pl}
        out["change"] = {"visits": _change(visits, pv), "leads": _change(out["leads"], pl)}
    return out


def rows_by_day(db: Session, client_id, subject: str, first: date, last: date) -> dict:
    """Строки дней first..last счетчика subject: {день: {группа или «ai:система»: {visits, leads, leads_set}}}. День без
    итоговой строки (bucket = total) не собран и в результат не входит. Одно чтение для вкладки «Источники и заявки»
    и недельного отчета (#719): суммы окон и правила «нет данных» у них общие (`window_sums`)."""
    stored = db.scalars(select(SiteTrafficDay).where(
        SiteTrafficDay.client_id == client_id, SiteTrafficDay.subject == subject,
        SiteTrafficDay.day >= first, SiteTrafficDay.day <= last)).all()
    by_day = defaultdict(dict)
    for r in stored:
        cell = {"visits": r.visits, "leads": r.leads, "leads_set": r.leads_set}
        if r.bucket != "ai":
            by_day[r.day][r.bucket] = cell
            continue
        by_day[r.day]["ai:" + r.system] = cell  # система ИИ отдельно и в сумме группы «нейросети»
        group = by_day[r.day].setdefault("ai", {"visits": 0, "leads": None, "leads_set": r.leads_set})
        group["visits"] += r.visits
        if r.leads is not None:
            group["leads"] = (group["leads"] or 0) + r.leads
    return {d: v for d, v in by_day.items() if "total" in v}  # день без итога не собран


def window_sums(rows: dict, first: date, last: date, fp: int | None) -> dict | None:
    """Суммы окна first..last по группам или None, если в окне есть несобранный день (см. `_window`)."""
    return _window(rows, first, last, fp)


ENGINES = {"yandex": "search_yandex", "google": "search_google"}  # фильтр «Яндекс» и «Google» (Issue #865)


def report(db: Session, client_id, days: int = 28, window: tuple | None = None, engine: str = "all") -> dict:
    """Ответ GET /api/site/traffic-sources: визиты и заявки по группам источника за окно days (28 или 90) и прежнее
    окно той же длины целиком. Только чтение. window: (первый, последний день) произвольного диапазона вместо days
    (Issue #865): окно целиком в собранных днях, иначе incomplete_window; прежнее окно той же длины сразу перед ним.
    engine: all (все группы), yandex или google: остается только строка поиска этой системы (визиты из ее поиска по
    последнему переходу Метрики, числа Google Search Console здесь не участвуют), итог тоже ее; другая система в
    ответ не попадает."""
    if window is not None:
        days = (window[1] - window[0]).days + 1
    elif isinstance(days, bool) or days not in WINDOWS:
        raise ReportError("bad_days")
    if engine != "all" and engine not in ENGINES:
        raise ReportError("bad_source")
    body = {"status": "no_data", "reason": None, "days": days, "period": None, "previous_period": None,
            "previous_reason": None, "data_from": None, "fetched_at": None, "leads": None, "leads_text": None,
            "rows": [], "ai": [], "total": None, "notes": list(NOTES), "domains_version": AI_DOMAINS_VERSION,
            "engine": engine}
    site = db.scalar(select(Site).where(Site.client_id == client_id))
    conn = conns.get(db, client_id)
    closed = sh.gate("goals", site, conn)
    if closed is not None:
        body.update(status=closed["status"], reason=closed["reason"])
        return body
    subject = sh.subject_of("goals", site)
    state = db.get(SiteTrafficState, client_id)
    fp = lead_goals.fingerprint(lead_goals.chosen(site))
    mine = (SiteTrafficDay.client_id == client_id, SiteTrafficDay.subject == subject, SiteTrafficDay.bucket == "total")
    oldest, last = db.execute(select(func.min(SiteTrafficDay.day), func.max(SiteTrafficDay.day)).where(*mine)).one()
    if last is None:
        body["reason"] = ("subject_changed" if state is not None and state.subject != subject
                          else "not_collected_yet" if state is None or state.status == "ok" else unpack(state.error)[0])
        if state is not None and state.status == "error" and state.subject == subject:
            body["status"] = "error"
        return body
    if window is not None:
        first, last = window  # окно, которого нет в собранных днях, дает incomplete_window (дней не хватает)
    else:
        first = last - timedelta(days=days - 1)
    prev_last = first - timedelta(days=1)
    prev_first = prev_last - timedelta(days=days - 1)
    by_day = rows_by_day(db, client_id, subject, prev_first, last)  # строки только двух окон, остальные дни не нужны
    cur = _window(by_day, first, last, fp)
    body["period"] = {"from": first.isoformat(), "to": last.isoformat()}
    if cur is None:
        body["reason"] = "incomplete_window"
        return body
    # первый визит в хранимых днях позже самого раннего дня: до него, вероятно, счетчика еще не было (Метрика дает
    # пустые дни). Нули до первого визита не выдаются за измеренные: прежнее окно, начатое раньше, не сравнивается,
    # а нынешнее отдается с датой первого визита (экран подписывает «данные с ...»)
    data_from = db.scalar(select(func.min(SiteTrafficDay.day)).where(*mine, SiteTrafficDay.visits > 0))
    body["fetched_at"] = sh._iso(state.fetched_at) if state is not None and state.fetched_at else None
    status, reason = _status(conn, state, subject)
    if data_from is None:
        # ни одного визита во всех хранимых днях: новый счетчик или счетчик не стоит на сайте. «0, без изменений» не
        # показываем: это «нет данных», а не измеренный ноль. Но только при свежем удачном сборе: нужное действие,
        # сбой или устаревший сбор важнее (иначе клиент с отозванными правами ждал бы «визитов еще нет»)
        if status == "ok":
            status, reason = "no_data", "no_visits_yet"
        body.update(status=status, reason=reason, period=None)
        return body
    leading = data_from is not None and data_from > oldest
    if leading and data_from > first:
        body["data_from"] = data_from.isoformat()
    prev = _window(by_day, prev_first, prev_last, fp)
    if prev is not None and leading and data_from > prev_first:
        prev, body["previous_reason"] = None, "before_first_visit"
    elif prev is None:
        body["previous_reason"] = "no_previous_window"
    if prev is not None:
        body["previous_period"] = {"from": prev_first.isoformat(), "to": prev_last.isoformat()}
    if fp is None:
        body.update(leads="not_chosen", leads_text=sh.LEADS_NOT_CHOSEN)
    elif not cur["leads_ok"]:
        body.update(leads="no_data", leads_text=sh.LEADS_NO_DATA)
    else:
        body["leads"] = "ok"
    body["rows"] = [_line(k, LABELS[k], cur, prev) for k in BUCKETS]
    body["ai"] = [_line("ai:" + s, AI_LABELS[s], cur, prev) for s in AI_SYSTEMS]
    for item in body["ai"]:
        item["key"] = item["key"].removeprefix("ai:")
    body["total"] = _line("total", "Все источники", cur, prev)
    if engine != "all":
        # фильтр системы: группа поиска этой системы и больше ничего (итог сайта, нейросети и прочее не показываются)
        mine = [r for r in body["rows"] if r["key"] == ENGINES[engine]]
        body.update(rows=mine, ai=[], total=mine[0], engine=engine)
    if status == "ok" and not cur["cells"].get("total", (0, 0))[0]:
        # визиты были раньше, а за окно ни одного: ноль измерен, но похож на снятый счетчик, экран просит проверить
        reason = "no_visits_in_window"
    body.update(status=status, reason=reason)
    return body


def _status(conn, state, subject) -> tuple[str, str | None]:
    """Статус ответа по подключению и последнему сбору: нужное действие, затем сбой этого счетчика, затем
    устаревание; иначе ok."""
    if conn is not None and conn.status == "needs_action":
        return "action_required", conn.reason or "unknown"
    if state is not None and state.status == "error" and state.subject == subject:
        return "error", unpack(state.error)[0]  # подробность сбоя (Issue #759) только для диагностики, не для экрана
    if state is None or state.fetched_at is None or now() - state.fetched_at > timedelta(days=FRESH_DAYS):
        return "stale", None
    return "ok", None


def safe_report(db: Session, client_id, days: int, window: tuple | None = None, engine: str = "all") -> dict:
    """report с изоляцией сбоя: внутренняя ошибка дает status error без значений, класс ошибки в журнал."""
    try:
        return report(db, client_id, days, window=window, engine=engine)
    except ReportError:
        raise
    except Exception:  # noqa: BLE001 - сбой чтения не должен отдавать 500 с текстом; значения не пишем
        log.warning("разрезы по источникам: ответ не собран (%s)", type(sys.exc_info()[1]).__name__)
        db.rollback()
        return {"status": "error", "reason": "internal", "days": days, "period": None, "previous_period": None,
                "previous_reason": None, "data_from": None, "fetched_at": None, "leads": None, "leads_text": None,
                "rows": [], "ai": [], "total": None, "notes": list(NOTES), "domains_version": AI_DOMAINS_VERSION,
                "engine": engine}
