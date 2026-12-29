"""Популярные запросы Яндекс Вебмастера по сайту клиента (Issue #679, решение 153 предв., docs/STRATEGY.md, раздел 12).

Сбор: webmaster_collect (ClientRun.queries) под флагом ECHO_WM_QUERIES (решение 958: включен по умолчанию), раз в сутки
из token_health, тем же токеном и правом webmaster:hostinfo, что остальные числа Вебмастера. Здесь: проверка и запись
снимка (record, record_error), стирание (erase), чтение для админки (view) и для стратегии (by_key).

Правила (AGENTS.md «Честность», решение 78):
- только агрегаты по запросу (показы, клики, средняя позиция за окно), без данных посетителей; запрос со страницей не
  связывается (ловушка 2.2 docs/LIDA-ANALYTICS-CASE.md);
- запрос, похожий на ПДн (pii.kinds: почта, телефон, ИНН, имена с отчеством и т. п.), не сохраняется, считается в
  dropped_pii; это первая ступень, а не гарантия (pii.py);
- «нет данных» не ноль: Яндекс ответил без запросов = status empty, сбой = status error с кодом, прежний снимок того
  же сайта и его дата остаются; показатель, которого нет у строки, None;
- наружу (ech-content на GitHub, тред на подписке, внешние модели) уходят только общие фразы после маски
  (phrases_export, решение 1853);
- в публичные журналы (итог token-health-run) идут только счетчики исходов, без запросов и чисел (решение 110).
"""
import copy
import os
import re
from datetime import date, datetime, timedelta

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from echo_api import connections as conns
from echo_api import pii
from echo_api import site_health as sh
from echo_api import strategy as st
from echo_api.models import Connection, SearchSplit, Site, Strategy, WeeklySignal, WmQuery, now

MAX_ROWS = 500
MAX_QUERY = 200  # как запрос темы в наборе (strategy.LIMITS)
ERROR_CODES = frozenset({"error", "yandex_unavailable", "token_rejected", "rate_limited", "bad_response", "timeout",
                         "not_found", "forbidden", "not_indexed", "not_loaded"})
STALE_DAYS = 7  # снимок старше: в админке помечен «устарел» (сбор остановлен или флаг выключен)


def enabled() -> bool:
    """Сбор популярных запросов включен (переменная окружения служб echo-token-health и echo-api). С решения 958 включен
    по умолчанию: спрос сайта нужен анализу с первого дня; выключается ECHO_WM_QUERIES=0 (или off)."""
    return os.getenv("ECHO_WM_QUERIES", "1").strip().lower() not in ("0", "off")


# Сверх pii.kinds (приемка PR 699, С2): запросы поиска строчные, а правила ФИО в pii.py ищут заглавные буквы; номер
# карты и ник в соцсети pii.kinds не ищет.
CARD_RE = re.compile(r"(?<!\d)\d(?:[ \-]?\d){12,18}(?!\d)")
HANDLE_RE = re.compile(r"(?<![\w@])@[A-Za-z0-9_.]{3,}")


def looks_personal(text: str) -> bool:
    """Запрос похож на ПДн: pii.kinds как есть; он же с заглавными буквами слов без словарных имен (names=False:
    «юрист владимир» это город, а «иванов иван иванович» ловится отчеством); номер карты (13-19 цифр с проверкой
    Луна); ник «@имя». Первая ступень, а не гарантия (pii.py)."""
    if pii.kinds(text) or pii.kinds(text.title(), names=False) or HANDLE_RE.search(text):
        return True
    return any(pii.luhn(re.sub(r"\D", "", m.group(0))) for m in CARD_RE.finditer(text))


def _encodable(text: str) -> bool:
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:  # одиночный суррогат (\ud800) ломает запись в базу и разбор JSON
        return False
    return True


def clean_rows(raw: list) -> tuple[list, int]:
    """Строки ответа Яндекса -> (строки для записи, число отброшенных как похожие на ПДн). Запрос чистится как тема
    набора (strategy.clean: управляющие и невидимые знаки), пустой и длиннее MAX_QUERY отбрасывается (не обрезается:
    обрезанный запрос это другой запрос). Повтор запроса (после очистки) не пишется дважды. По убыванию показов."""
    out, seen, dropped = [], set(), 0
    for row in raw[:MAX_ROWS]:
        text = " ".join(st.clean(row["query"]).split())
        if not text or len(text) > MAX_QUERY or not _encodable(text):
            continue
        if looks_personal(text):
            dropped += 1
            continue
        low = text.lower()
        if low in seen:
            continue
        seen.add(low)
        out.append({"query": text, "shows": row["shows"], "clicks": row["clicks"], "position": row["position"]})
    out.sort(key=lambda r: (-r["shows"], r["query"]))
    return out, dropped


def _day(value: str | None) -> date | None:
    try:
        return date.fromisoformat(value) if value else None
    except ValueError:
        return None


def _status(db: Session, client_id, *, lock: bool = True) -> str | None:
    query = select(Connection.status).where(Connection.client_id == client_id, Connection.provider == "yandex")
    return db.scalar(query.with_for_update(read=True) if lock else query)


def hold_connection(db: Session, client_id) -> None:
    """Взять строку подключения Яндекса до REPORT_LOCK_NS, в том же порядке, что connections.revoke и save_tokens."""
    _status(db, client_id)


def generation(db: Session, client_id, blob: bytes | None = None) -> tuple | None:
    """Поколение токенов Яндекса: (provider_uid, refreshed_at). refreshed_at меняют только выдача токенов при
    подключении (connections.save_tokens) и их обновление, provider_uid меняет другой аккаунт. Сборщик запоминает
    поколение, когда берет токен (webmaster_collect.ClientRun.token), и передает в record: ответ, запрошенный токеном
    прежнего аккаунта или до отключения и повторного подключения, не ляжет (дополнительная проверка PR 699, P2).
    blob: шифртекст взятого токена (connections.access): если в строке уже другой токен (выданы новые между чтением
    токена и этим чтением), поколение неизвестно, None, и запись снимка будет отклонена."""
    row = db.execute(select(Connection.provider_uid, Connection.refreshed_at, Connection.access_token_enc)
                     .where(Connection.client_id == client_id, Connection.provider == "yandex")).first()
    if row is None or blob is not None and row[2] != blob:
        return None
    return (row[0], row[1])


def _current_generation(db: Session, client_id) -> tuple[str | None, tuple | None]:
    """Статус и поколение подключения. Строка берется на чтение под блокировкой до конца транзакции: отзыв
    (connections.revoke, UPDATE этой строки) и новые токены (save_tokens, refresh) ждут записи снимка, отзыв стирает
    его; записанный после отзыва или смены токенов снимок не ляжет."""
    row = db.execute(select(Connection.status, Connection.provider_uid, Connection.refreshed_at)
                     .where(Connection.client_id == client_id, Connection.provider == "yandex")
                     .with_for_update(read=True)).first()
    return (None, None) if row is None else (row[0], (row[1], row[2]))


def _writable(db: Session, client_id, issued: tuple | None) -> str | None:
    """None: писать можно. Иначе итог отказа: revoked (подключение не активно) или reissued (токены выданы заново
    или другим аккаунтом после того, как сборщик взял свой токен; issued None тоже отказ: поколение не известно)."""
    status, current = _current_generation(db, client_id)
    if status != "active":
        return "revoked"
    if issued is None or current != tuple(issued):
        return "reissued"
    return None


def _row(db: Session, client_id) -> WmQuery | None:
    return db.scalar(select(WmQuery).where(WmQuery.client_id == client_id).with_for_update())


def record(db: Session, client_id, host_id: str, got: dict,
           period: tuple[date | None, date | None], started: datetime, *,
           issued: tuple | None) -> str:
    """Записать снимок. got: ответ yandex_api.webmaster_popular_queries или
    webmaster_query_analytics_queries. period: запрошенный период (если Яндекс
    своего не прислал; пара None: период неизвестен). issued: поколение токенов (generation), с которым сделан запрос.
    Запись ложится, только если подключение Яндекса активно, поколение то же и в базе нет попытки новее started.
    Возвращает итог: ok, empty, older (в базе попытка новее), revoked (подключение отозвано) или reissued (токены
    выданы заново). Не фиксирует транзакцию."""
    host = sh.norm_subject(host_id)
    rows, dropped = clean_rows(got.get("rows") or [])
    refused = _writable(db, client_id, issued)
    if refused is not None:
        return refused
    row = _row(db, client_id)
    if row is not None and row.attempted_at > started:
        return "older"
    status = "ok" if rows else "empty"
    named = (_day(got.get("date_from")), _day(got.get("date_to")))
    first, last = named if None not in named else period
    values = {"host_id": host, "status": status, "error": None, "rows": rows if rows else None,
              "total": got.get("total"), "dropped_pii": dropped,
              "period_from": first,
              "period_to": last,
              "fetched_at": started, "attempted_at": started}
    if row is None:
        db.add(WmQuery(client_id=client_id, **values))
    else:
        for name, value in values.items():
            setattr(row, name, value)
    db.flush()
    return status


def record_error(db: Session, client_id, host_id: str, code: str, started: datetime, *,
                 issued: tuple | None) -> bool:
    """Сбор не удался: прежний снимок того же сайта и его дата остаются, строка получает status error и код из
    ERROR_CODES (иное становится error). Снимок другого сайта стирается: к новому сайту он не относится. Не
    фиксирует транзакцию. False: в базе попытка новее, подключение Яндекса не активно или токены выданы заново после
    запроса (issued, как в record)."""
    host = sh.norm_subject(host_id)
    code = code if code in ERROR_CODES else "error"
    if _writable(db, client_id, issued) is not None:
        return False  # после отключения и смены аккаунта строки нет и не появляется
    row = _row(db, client_id)
    if row is None:
        db.add(WmQuery(client_id=client_id, host_id=host, status="error", error=code, rows=None, dropped_pii=0,
                       attempted_at=started))
        db.flush()
        return True
    if row.attempted_at > started:
        return False
    if row.host_id != host:
        row.rows, row.total, row.dropped_pii = None, None, 0
        row.period_from, row.period_to, row.fetched_at = None, None, None
    row.host_id, row.status, row.error, row.attempted_at = host, "error", code, started
    db.flush()
    return True


def last_attempt(db: Session, client_id, host_id: str) -> datetime | None:
    row = db.get(WmQuery, client_id)
    return row.attempted_at if row is not None and row.host_id == sh.norm_subject(host_id) else None


YANDEX_REASONS = ("есть показы в Яндексе", "сайт уже на первой странице Яндекса")


def _scrub(result: dict) -> dict | None:
    """Копия результата стратегии без данных Вебмастера: карточка yandex, причины приоритета из запросов, причина
    решения «уже на первой странице» (заменяется нейтральной), сводка yandex_queries. None: стирать нечего. Решение
    темы и план месяца не меняются (plan_sha и согласование остаются)."""
    out = copy.deepcopy(result)
    changed = False
    for card in out.get("topics") or []:
        if not isinstance(card, dict):
            continue
        if card.get("yandex") is not None:
            card["yandex"] = None
            changed = True
        why = card.get("decision_reason")
        if isinstance(why, str) and st.FIRST_PAGE_REASON in why:  # и внутри «решение Echo AI: ... (правило: ...)»
            card["decision_reason"] = why.replace(st.FIRST_PAGE_REASON, st.FIRST_PAGE_ERASED)
            changed = True
        reasons = card.get("reasons")
        if isinstance(reasons, list):
            kept = [r for r in reasons if not (isinstance(r, str) and r.startswith(YANDEX_REASONS))]
            if len(kept) != len(reasons):
                card["reasons"] = kept
                changed = True
    yq = out.get("yandex_queries")
    if isinstance(yq, dict) and yq.get("status") not in (None, "no_data", "erased"):
        out["yandex_queries"] = {"status": "erased"}
        changed = True
    return out if changed else None


def erase(db: Session, client_id) -> None:
    """Стереть запросы Вебмастера клиента: снимок и их следы в сохраненных версиях стратегии (показы, клики, позиция в
    карточке и причинах). Вызывается при отключении Яндекса и смене аккаунта Яндекса (connections). Версии стратегии
    иначе не меняются: исключение из «после записи меняется только согласование» (приемка PR 699, С1), второе такое же
    у чисел Google (strategy_service.erase_google). Не фиксирует транзакцию.
    Сначала блокировка сборки недельного отчета клиента (как у connections.erase_google_data): сборка читает снимок
    запросов в своей транзакции и без этого записала бы находки по запросам уже после стирания (Issue #720)."""
    db.execute(select(func.pg_advisory_xact_lock(conns.REPORT_LOCK_NS, conns.report_lock_key(client_id))))
    db.execute(delete(WmQuery).where(WmQuery.client_id == client_id))
    # числа переходов по названию компании (Issue #2055) посчитаны из тех же запросов
    db.execute(delete(SearchSplit).where(SearchSplit.client_id == client_id, SearchSplit.system == "yandex"))
    # находки недельных сигналов по запросам Яндекса (Issue #720): HMAC-ключи запросов, текста в них нет, но и ключей
    # после отключения Яндекса не остается
    db.execute(delete(WeeklySignal).where(WeeklySignal.client_id == client_id, WeeklySignal.system == "yandex",
                                          WeeklySignal.subject_kind == "query"))
    from echo_api import weekly_signals as wsig  # здесь, а не наверху: weekly_signals читает этот модуль
    wsig.forget_queries(db, client_id)
    for row in db.scalars(select(Strategy).where(Strategy.client_id == client_id).with_for_update()):
        cleaned = _scrub(row.result) if isinstance(row.result, dict) else None
        if cleaned is not None:
            row.result = cleaned
        if isinstance(row.inputs, list) and any(isinstance(i, dict) and i.get("name") == "yandex_queries"
                                                and i.get("status") not in ("no_data", "erased") for i in row.inputs):
            row.inputs = [{"name": "yandex_queries", "status": "erased", "at": None}
                          if isinstance(i, dict) and i.get("name") == "yandex_queries" else i for i in row.inputs]
    db.flush()


def _current(db: Session, client_id) -> tuple[WmQuery | None, str | None]:
    """Снимок, относящийся к нынешнему сайту Вебмастера клиента, и причина, если его нет."""
    site = db.scalar(select(Site).where(Site.client_id == client_id))
    if site is None:
        return None, "no_site"
    if not site.webmaster_host_id:
        return None, "no_host"
    row = db.get(WmQuery, client_id)
    if row is None:
        return None, "not_collected" if enabled() else "disabled"
    if row.host_id != sh.norm_subject(site.webmaster_host_id):
        return None, "host_changed"
    return row, None


REASONS = {
    "no_site": "сайт клиента не указан",
    "no_host": "сайт в Яндекс Вебмастере не выбран",
    "disabled": "сбор запросов Яндекса выключен (ECHO_WM_QUERIES)",
    "not_collected": "запросы еще не собирались (сбор раз в сутки)",
    "host_changed": "сайт Вебмастера сменился: запросы прежнего сайта не показываются, новые придут со сбором",
    "empty": "Яндекс не прислал запросов за период: сайт новый или показов мало",
    "error": "сбор не удался",
    "yandex_unavailable": "Яндекс не ответил",
    "token_rejected": "Яндекс отклонил доступ: нужно переподключить Яндекс",
    "rate_limited": "Яндекс попросил подождать (лимит запросов)",
    "bad_response": "ответ Яндекса не разобран",
    "timeout": "не хватило времени на клиента, продолжит следующий сбор",
    "not_found": "сайт удален из Вебмастера",
    "forbidden": "Яндекс отказал в правах на сайт: подтвердите права в Вебмастере",
    "not_indexed": "Яндекс отвечает, что сайта нет в поиске",
    "not_loaded": "Яндекс еще собирает данные по сайту: так бывает, если он недавно добавлен в Вебмастер",
}


def _iso(value):
    return value.isoformat() if value is not None else None


def view(db: Session, client_id) -> dict:
    """Для админки (экран «Набор тем»): статус, причина, период, дата снимка и строки по убыванию показов.
    Нет снимка или он про другой сайт: rows пустой список и причина, а не нули."""
    row, why = _current(db, client_id)
    out = {"status": "no_data", "reason": why, "reason_text": REASONS.get(why), "error": None, "period_from": None,
           "period_to": None, "fetched_at": None, "attempted_at": None, "stale": False, "total": None,
           "dropped_pii": 0, "rows": [], "enabled": enabled()}
    if row is None:
        return out
    out.update({"status": row.status, "error": row.error, "period_from": _iso(row.period_from),
                "period_to": _iso(row.period_to), "fetched_at": _iso(row.fetched_at),
                "attempted_at": _iso(row.attempted_at), "total": row.total, "dropped_pii": row.dropped_pii,
                "rows": list(row.rows or [])})
    if row.status == "ok":
        out["reason"], out["reason_text"] = None, None
    elif row.status == "empty":
        out["reason"], out["reason_text"] = "empty", REASONS["empty"]
    else:
        out["reason"], out["reason_text"] = row.error, REASONS.get(row.error, REASONS["error"])
    if row.fetched_at is not None and (now() - row.fetched_at).days >= STALE_DAYS:
        out["stale"] = True
    return out


def by_key(db: Session, client_id, *, lock: bool = True) -> dict | None:
    """Для стратегии: {"keys": ключ темы (strategy.topic_key) -> {"shows", "clicks", "queries", "position"}, "meta":
    период, дата и статус снимка} по запросам последнего снимка нынешнего сайта. Запросы с одним ключом (словоформы,
    город, «цена») складываются: клики только если они известны у всех; позиция средняя, взвешенная показами, по
    запросам, где она известна (нет ни одной = None). Текст запросов Яндекса в стратегию не попадает (только ключ темы
    из набора). None: снимка нет или он старше STALE_DAYS (стратегия пишет «нет данных», а не старые числа), или
    Яндекс отключен. Строка подключения читается под блокировкой, как в record: отзыв, начатый во время сборки
    стратегии, ждет ее записи и стирает следы запросов и в новой версии (erase).
    `lock=False`: расчет без записи (экран, сводка чисел в сеансе READ ONLY, где блокировка запрещена)."""
    # needs_action: снимок собран, пока доступ был
    if _status(db, client_id, lock=lock) not in ("active", "needs_action"):
        return None
    row, _why = _current(db, client_id)
    if row is None or row.status == "error" and not row.rows:
        return None
    if row.fetched_at is None or now() - row.fetched_at >= timedelta(days=STALE_DAYS):
        return None
    keys: dict = {}
    weights: dict = {}
    for r in row.rows or []:
        key = st.topic_key(r["query"])
        if not key:
            continue
        agg = keys.setdefault(key, {"shows": 0, "clicks": 0, "queries": 0, "position": None})
        agg["shows"] += r["shows"]
        agg["clicks"] = None if agg["clicks"] is None or r.get("clicks") is None else agg["clicks"] + r["clicks"]
        agg["queries"] += 1
        if r.get("position") is not None and r["shows"]:
            w = weights.setdefault(key, [0.0, 0])
            w[0] += r["position"] * r["shows"]
            w[1] += r["shows"]
    for key, (total, shows) in weights.items():
        keys[key]["position"] = round(total / shows, 1)
    return {"keys": keys, "meta": {"period_from": _iso(row.period_from), "period_to": _iso(row.period_to),
                                   "fetched_at": _iso(row.fetched_at), "status": row.status,
                                   "count": len(row.rows or [])}}


# Кандидаты тем из запросов Яндекса (Issue #679, пакет П2 направления OpenSEO #962, решение 980): адаптация отбора по
# полосам позиций (searchPerformanceReport.ts). Параметры, а не константы смысла: менять только по данным клиентов.
CAND_MAX_WORDS = 3  # длиннее: результат уходит от темы
# полосы по округленной позиции
CAND_BANDS = (("top3", 4, 6, "рядом с первой тройкой"), ("page1", 11, 20, "рядом с первой страницей"))
CAND_MIN_SHOWS = 20  # как near_top в еженедельных сигналах (weekly_signals.NEAR_TOP_SHOWS)
CAND_PER_BAND = 3
CAND_TOTAL = 10


def _round_half_up(value: float) -> int:
    return int(value + 0.5)


def fresh(db: Session, client_id) -> tuple[WmQuery | None, str | None]:
    """Свежий снимок (кандидаты тем и queries_export) и причина «нет данных»: как by_key
    (подключение живо, снимок нынешнего сайта, не старше STALE_DAYS), но с кодом причины для сотрудника."""
    if _status(db, client_id) not in ("active", "needs_action"):
        return None, "not_connected"
    row, why = _current(db, client_id)
    if row is None:
        return None, why
    # причина по статусу раньше возраста: у первого сбора с ошибкой и у ошибки после смены сайта даты снимка нет
    # (record_error), и «снимок старше 7 дней» там была бы ложью (приемка PR 980, С1); причина та же, что в таблице
    if row.status == "error" and not row.rows:
        return None, row.error or "error"
    if row.status == "empty":
        return None, "empty"
    if row.fetched_at is None:
        return None, "not_collected"
    if now() - row.fetched_at >= timedelta(days=STALE_DAYS):
        return None, "stale"
    return row, None


CAND_REASONS = {**REASONS, "not_connected": "Яндекс не подключен",
                "stale": "снимок запросов старше 7 дней: сбор, похоже, остановлен"}


def candidates(db: Session, client_id, exclude=frozenset()) -> dict:
    """Кандидаты тем для сотрудника на экране «Набор тем»: запросы сайта, у которых в Яндексе уже есть показы и
    средняя позиция рядом с границей топ-3 (4-6) или первой страницы (11-20). Запросы не длиннее CAND_MAX_WORDS слов
    группируются по ключу темы (strategy.topic_key): показы складываются, позиция средняя, взвешенная показами; нужна
    сумма показов не меньше CAND_MIN_SHOWS. В полосе по CAND_PER_BAND по убыванию показов, всего не больше CAND_TOTAL.
    exclude: ключи тем, которые уже в наборе или отклонены. Нет свежего снимка: status no_data с причиной, а не пустой
    список, будто кандидатов нет. Только просмотр на экране."""
    row, why = fresh(db, client_id)
    out = {"status": "no_data", "reason": why, "reason_text": CAND_REASONS.get(why), "fetched_at": None,
           "min_shows": CAND_MIN_SHOWS, "max_words": CAND_MAX_WORDS, "per_band": CAND_PER_BAND, "total": CAND_TOTAL,
           "bands": [{"band": b, "from": lo, "to": hi, "text": text} for b, lo, hi, text in CAND_BANDS], "items": []}
    if row is None:
        return out
    groups: dict = {}
    for r in row.rows or []:
        query = r.get("query")
        if not isinstance(query, str) or not 0 < len(query.split()) <= CAND_MAX_WORDS:
            continue
        key = st.topic_key(query)
        if not key or key in exclude:
            continue
        g = groups.setdefault(key, {"shows": 0, "clicks": 0, "queries": 0, "pos": 0.0, "pos_shows": 0, "best": None})
        g["shows"] += r["shows"]
        g["clicks"] = None if g["clicks"] is None or r.get("clicks") is None else g["clicks"] + r["clicks"]
        g["queries"] += 1
        if r.get("position") is not None and r["shows"]:
            g["pos"] += r["position"] * r["shows"]
            g["pos_shows"] += r["shows"]
        if g["best"] is None or (r["shows"], -len(query), query) > g["best"][:3]:
            g["best"] = (r["shows"], -len(query), query)
    found: dict = {b: [] for b, *_ in CAND_BANDS}
    for key, g in groups.items():
        if g["shows"] < CAND_MIN_SHOWS or not g["pos_shows"]:
            continue
        pos = round(g["pos"] / g["pos_shows"], 1)  # полоса считается от показанного числа: 6,46 это «6,5», а не «4-6»
        for band, lo, hi, _text in CAND_BANDS:
            if lo <= _round_half_up(pos) <= hi:
                found[band].append({"query": g["best"][2], "band": band, "shows": g["shows"], "clicks": g["clicks"],
                                    "queries": g["queries"], "position": pos})
                break
    items: list = []
    for band, *_ in CAND_BANDS:
        found[band].sort(key=lambda c: (-c["shows"], c["query"]))
        items += found[band][:CAND_PER_BAND]
    items.sort(key=lambda c: (-c["shows"], c["query"]))
    out.update(status="ok", reason=None, reason_text=None, fetched_at=_iso(row.fetched_at), items=items[:CAND_TOTAL])
    return out
