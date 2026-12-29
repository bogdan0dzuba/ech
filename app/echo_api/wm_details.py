"""Подробности Яндекс Вебмастера клиента (Issue #973, этап 2, пакет П5 направления OpenSEO): отбор строк ответов своего
сайта, запись последнего снимка в wm_snapshot и сборка ответа для админки. Сети здесь нет: вызовы Яндекса делает
webmaster_collect (источник diagnostics и шаг details), адреса из ссылок не запрашиваются никогда.

Правила (AGENTS.md «Честность», docs/CABINET.md, раздел «Сборщик Вебмастера»):
- нет данных не ноль: нет строки снимка значит «нет данных», а не пустой список; отсутствие адреса в образцах Яндекса
  не значит исключение;
- сбой не обнуляет прежнее: при ошибке status, error и attempted_at меняются, items, fetched_at, api_count и truncated
  прежнего успеха того же сайта остаются; снимок другого сайта Вебмастера (сменили сайт клиента) при ошибке начинается
  заново без чужих данных;
- чужой сайт: адрес события и назначение ссылки обязаны быть сайтом клиента (имя без www); чужие строки пропускаются и
  считаются; source_url ссылки это чужой сайт по определению, он только хранится;
- текст из Яндекса проходит удаление управляющих символов и NUL и предел длины до записи в PostgreSQL.
"""
import os
from collections import Counter
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from echo_api import site_health as sh
from echo_api import wm_texts
from echo_api.models import Site, WmSnapshot
from echo_api.yandex_api import EVENT_NAME_RE, MAX_URL_LEN, WM_TITLE_MAX, clean_text, host_of, wm_address, wm_date

KINDS = ("diagnostics", "events", "links_history", "links_samples")
MAX_API_COUNT = 10**12  # count Яндекса больше этого не правдоподобен: «нет данных», а не сбой записи (приемка PR 1043)
STALE_AFTER = timedelta(days=7)  # снимок старше: показывается с пометкой stale
TOP_DOMAINS = 20
SEVERITY_ORDER = ("FATAL", "CRITICAL", "POSSIBLE_PROBLEM", "RECOMMENDATION")  # иная важность идет в конце
SHOWN_STATES = ("PRESENT", "UNDEFINED")  # ABSENT (проблемы нет) в ответ админки не идет


def enabled() -> bool:
    """Шаг details включен (переменная окружения службы echo-token-health). По умолчанию включен; ECHO_WM_DETAILS=off
    (или 0) выключает: вызовов Яндекса нет, строки снимков не меняются."""
    return os.getenv("ECHO_WM_DETAILS", "on").strip().lower() not in ("0", "off")


# ---- отбор строк ответов ---------------------------------------------------------------------------------------


def when(value) -> datetime:
    """Момент для сравнения: разобранная дата ISO, без пояса считается UTC; нет даты это самый ранний."""
    try:
        at = datetime.fromisoformat(value) if isinstance(value, str) else None
    except ValueError:
        at = None
    if at is None:
        return datetime.min.replace(tzinfo=UTC)
    return at if at.tzinfo else at.replace(tzinfo=UTC)


def _text(value, limit):
    return clean_text(value, limit)


def own_events(rows, site_host: str):
    """Строки событий страниц своего сайта: (строки, чужих, повторов адреса). Адрес чужого сайта пропускается и
    считается (foreign); target_url хранится, только если это тот же сайт, иначе None. title до WM_TITLE_MAX знаков без
    управляющих символов (повторная очистка перед записью в PostgreSQL). Повтор адреса: остается строка с поздней
    event_date (при равенстве первая). Порядок: по убыванию event_date, затем адрес."""
    best, foreign, repeats = {}, 0, 0
    for row in rows or ():
        url = wm_address(row.get("url")) if isinstance(row, dict) else None
        event = row.get("event") if url is not None else None
        if url is None or not isinstance(event, str) or not EVENT_NAME_RE.fullmatch(event):
            continue
        if not site_host or host_of(url) != site_host:
            foreign += 1
            continue
        target = wm_address(row.get("target_url"))
        http = row.get("bad_http_status")
        status = row.get("excluded_url_status")
        clean = {"url": url, "title": _text(row.get("title"), WM_TITLE_MAX),
                 "event_date": wm_date(row.get("event_date")), "last_access": wm_date(row.get("last_access")),
                 "event": event,
                 "excluded_url_status": status if isinstance(status, str) and EVENT_NAME_RE.fullmatch(status)
                 else None,
                 "bad_http_status": http if isinstance(http, int) and not isinstance(http, bool)
                 and 100 <= http <= 599 else None,
                 "target_url": target if target is not None and host_of(target) == site_host else None}
        if url in best:
            repeats += 1
            if when(clean["event_date"]) <= when(best[url]["event_date"]):
                continue
        best[url] = clean
    out = sorted(best.values(), key=lambda r: r["url"])
    out.sort(key=lambda r: when(r["event_date"]), reverse=True)
    return out, foreign, repeats


def own_links(rows, site_host: str):
    """Образцы внешних ссылок на свой сайт: (строки, чужих). destination_url обязан быть сайтом клиента, иначе строка
    пропускается и считается (foreign). source_url чужой сайт: хранится, только если http(s) и не длиннее MAX_URL_LEN,
    иначе None; его никто не запрашивает."""
    out, foreign = [], 0
    for row in rows or ():
        destination = wm_address(row.get("destination_url")) if isinstance(row, dict) else None
        if destination is None:
            continue
        if not site_host or host_of(destination) != site_host:
            foreign += 1
            continue
        source = wm_address(row.get("source_url"))
        out.append({"source_url": source if source is not None and len(source) <= MAX_URL_LEN else None,
                    "destination_url": destination, "discovery_date": wm_date(row.get("discovery_date")),
                    "source_last_access_date": wm_date(row.get("source_last_access_date"))})
    return out, foreign


def domains(rows, top: int = TOP_DOMAINS) -> dict:
    """Сводка по доменам источников: сколько образцов ссылок на домен (имя без www), не больше top самых частых.
    Это собственный подсчет Echo AI по прочитанным образцам, а не данные Яндекса и не оценка ссылок."""
    count = Counter()
    for row in rows or ():
        host = host_of(row.get("source_url") or "")
        if host:
            count[host] += 1
    ranked = sorted(count.items(), key=lambda kv: (-kv[1], kv[0]))
    return {"own_count": True, "total_domains": len(count), "top": [{"domain": d, "links": n} for d, n in ranked[:top]]}


# ---- хранение --------------------------------------------------------------------------------------------------


def last_attempt(db: Session, client_id, kind: str, host_id: str):
    """Время последней попытки по виду для этого сайта Вебмастера; другой сайт или строки нет: None (пауза не
    действует)."""
    row = db.execute(select(WmSnapshot.host_id, WmSnapshot.attempted_at).where(
        WmSnapshot.client_id == client_id, WmSnapshot.kind == kind)).first()
    return row[1] if row is not None and row[0] == host_id else None


def record_ok(db: Session, client_id, kind: str, host_id: str, items: dict, api_count, truncated: bool,
              at: datetime) -> bool:
    """Записать успешное чтение: items заменяются целиком, ошибка снимается. Запись, у которой попытка старше записанной
    (параллельный прогон новее), отбрасывается: False. Коммитит вызывающий."""
    if kind not in KINDS:
        raise ValueError("kind")
    if not isinstance(api_count, int) or isinstance(api_count, bool) or not 0 <= api_count <= MAX_API_COUNT:
        api_count = None
    values = {"client_id": client_id, "kind": kind, "host_id": host_id, "attempted_at": at, "fetched_at": at,
              "status": "ok", "error": None, "api_count": api_count, "truncated": bool(truncated), "items": items}
    stmt = insert(WmSnapshot).values(**values)
    stmt = stmt.on_conflict_do_update(
        constraint="uq_wm_snapshot_kind",
        set_={k: v for k, v in values.items() if k not in ("client_id", "kind")},
        where=WmSnapshot.attempted_at <= at).returning(WmSnapshot.id)
    return db.execute(stmt).first() is not None  # DO UPDATE не сработал (запись старее): строк не вернулось


def record_error(db: Session, client_id, kind: str, host_id: str, code: str, at: datetime) -> bool:
    """Записать неудачную попытку: код из site_health.ERROR_CODES (иной это «error»), status и attempted_at. Прежние
    items, fetched_at, api_count и truncated того же сайта остаются; у снимка другого сайта Вебмастера они сбрасываются
    (данные чужого сайта не переносятся). Строки еще нет: создается без данных. Запись старее записанной отбрасывается.
    Коммитит вызывающий."""
    if kind not in KINDS:
        raise ValueError("kind")
    code = code if code in sh.ERROR_CODES else "error"
    row = db.scalar(select(WmSnapshot).where(WmSnapshot.client_id == client_id, WmSnapshot.kind == kind)
                    .with_for_update())
    if row is None:
        stmt = insert(WmSnapshot).values(client_id=client_id, kind=kind, host_id=host_id, attempted_at=at,
                                         fetched_at=None, status="error", error=code, api_count=None,
                                         truncated=False, items=None).on_conflict_do_nothing(
            constraint="uq_wm_snapshot_kind").returning(WmSnapshot.id)
        if db.execute(stmt).first() is not None:
            return True
        row = db.scalar(select(WmSnapshot).where(WmSnapshot.client_id == client_id, WmSnapshot.kind == kind)
                        .with_for_update())
        if row is None:
            return False
    if row.attempted_at > at:
        return False
    if row.host_id != host_id:
        row.host_id, row.fetched_at, row.api_count, row.truncated, row.items = host_id, None, None, False, None
    row.status, row.error, row.attempted_at = "error", code, at
    return True


# ---- ответ админки ---------------------------------------------------------------------------------------------


def _iso(value):
    return value.isoformat() if value is not None else None


def _severity_rank(severity) -> int:
    return SEVERITY_ORDER.index(severity) if severity in SEVERITY_ORDER else len(SEVERITY_ORDER)


def problems_view(items) -> dict:
    """Проблемы диагностики для админки: только PRESENT и UNDEFINED, по важности из ответа Яндекса (FATAL, CRITICAL,
    POSSIBLE_PROBLEM, RECOMMENDATION, иное в конце), внутри важности по коду. К каждой тексту wm_texts простыми
    словами (неизвестный код: «описания у нас пока нет»). Важность берется из ответа, не из словаря. checked: сколько
    проблем Яндекс проверил (PRESENT и ABSENT); unknown_state: у скольких состояние нам незнакомо (в списке их нет).
    Без этих чисел пустой список нельзя отличить от «ничего не проверено»."""
    every = [r for r in (items or {}).get("problems") or [] if isinstance(r, dict)]
    rows = [r for r in every if r.get("state") in SHOWN_STATES]
    rows.sort(key=lambda r: (_severity_rank(r.get("severity")), r.get("code") or ""))
    shown = [{**r, **wm_texts.problem(r["code"])} for r in rows]
    by_severity = Counter(r.get("severity") or "UNKNOWN" for r in rows if r["state"] == "PRESENT")
    return {"problems": shown, "present": dict(by_severity), "bad_codes": (items or {}).get("bad_codes") or 0,
            "checked": sum(r.get("state") in ("PRESENT", "ABSENT") for r in every),
            "unknown_state": sum(r.get("state") not in ("PRESENT", "ABSENT", "UNDEFINED") for r in every)}


def events_view(items) -> dict:
    """События страниц для админки: к строке добавлена причина исключения простыми словами (wm_texts.reason)."""
    rows = []
    for r in (items or {}).get("rows") or []:
        reason = wm_texts.reason(r.get("excluded_url_status")) if r.get("excluded_url_status") else None
        rows.append({**r, "reason": reason})
    removed = Counter(r["excluded_url_status"] for r in rows if r.get("event") == "REMOVED_FROM_SEARCH"
                      and r.get("excluded_url_status"))
    return {"rows": rows, "removed_by_reason": dict(removed),
            "skipped": {k: (items or {}).get(k) or 0 for k in ("foreign", "bad", "duplicates")}}


def links_samples_view(items) -> dict:
    rows = (items or {}).get("rows") or []
    return {"rows": rows, "domains": domains(rows),
            "skipped": {k: (items or {}).get(k) or 0 for k in ("foreign", "bad")}}


def history_view(items) -> dict:
    return {"points": (items or {}).get("points") or [], "skipped": {"bad": (items or {}).get("bad") or 0}}


_VIEWS = {"diagnostics": problems_view, "events": events_view, "links_samples": links_samples_view,
          "links_history": history_view}
_NO_DATA = {"diagnostics": "проблемы сайта от Яндекса еще не получены",
            "events": "события страниц от Яндекса еще не получены",
            "links_samples": "образцы внешних ссылок от Яндекса еще не получены",
            "links_history": "число внешних ссылок по дням от Яндекса еще не получено"}


def kind_view(row, current_host, now: datetime, kind: str) -> dict:
    """Один вид для админки. Нет строки: status no_data с причиной (не ноль и не пустой список). stale: снимок относится
    не к нынешнему сайту Вебмастера клиента (stale_reason other_host) или получен давно (old, старше 7 дней)."""
    if row is None:
        return {"status": "no_data", "reason": _NO_DATA[kind], "attempted_at": None, "fetched_at": None, "error": None,
                "api_count": None, "truncated": False, "stale": False, "stale_reason": None, "items": None}
    reason = None
    if current_host is None or row.host_id != current_host:
        reason = "other_host"
    elif row.fetched_at is not None and now - row.fetched_at > STALE_AFTER:
        reason = "old"
    out = {"status": row.status, "reason": None, "attempted_at": _iso(row.attempted_at),
           "fetched_at": _iso(row.fetched_at), "error": row.error, "api_count": row.api_count,
           "truncated": bool(row.truncated), "stale": reason is not None, "stale_reason": reason,
           "snapshot_host_id": row.host_id, "items": None}
    if row.items is not None:
        out["items"] = _VIEWS[kind](row.items)
    else:
        out["reason"] = "данных нет: последняя попытка не удалась, прежних данных нет"
    return out


def view(db: Session, client_id, now: datetime | None = None) -> dict:
    """Ответ GET /api/admin/clients/{id}/webmaster-details: по каждому виду статус, даты, код ошибки, api_count,
    truncated, stale и разобранные данные с текстами. Только чтение."""
    now = now or datetime.now(UTC)
    host = db.scalar(select(Site.webmaster_host_id).where(Site.client_id == client_id))
    rows = {r.kind: r for r in db.scalars(select(WmSnapshot).where(WmSnapshot.client_id == client_id))}
    return {"host_id": host, "kinds": {k: kind_view(rows.get(k), host, now, k) for k in KINDS}}
