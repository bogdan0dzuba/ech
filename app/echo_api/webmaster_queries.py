"""Популярные запросы Яндекс Вебмастера по сайту клиента (Issue #679, решение 148 предв., docs/STRATEGY.md, раздел 12).

Сбор: webmaster_collect (ClientRun.queries) под флагом ECHO_WM_QUERIES=1 (по умолчанию выключен), раз в сутки из
token_health, тем же токеном и правом webmaster:hostinfo, что остальные числа Вебмастера. Здесь: проверка и запись
снимка (record, record_error), стирание (erase), чтение для админки (view) и для стратегии (by_key).

Правила (AGENTS.md «Честность», решение 78):
- только агрегаты по запросу (показы, клики, средняя позиция за окно), без данных посетителей; запрос со страницей не
  связывается (ловушка 2.2 docs/LIDA-ANALYTICS-CASE.md);
- запрос, похожий на ПДн (pii.kinds: почта, телефон, ИНН, имена с отчеством и т. п.), не сохраняется, считается в
  dropped_pii; это первая ступень, а не гарантия (pii.py);
- «нет данных» не ноль: Яндекс ответил без запросов = status empty, сбой = status error с кодом, прежний снимок того
  же сайта и его дата остаются; показатель, которого нет у строки, None;
- наружу (ech-content на GitHub, тред на подписке, внешние модели) снимок не выгружается: это решение владельца и
  юриста (локализация и трансграничная передача), выгрузки в коде нет;
- в публичные журналы (итог token-health-run) идут только счетчики исходов, без запросов и чисел (решение 110).
"""
import os
from datetime import date, datetime

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from echo_api import pii
from echo_api import site_health as sh
from echo_api import strategy as st
from echo_api.models import Connection, Site, WmQuery, now

MAX_ROWS = 500
MAX_QUERY = 200  # как запрос темы в наборе (strategy.LIMITS)
ERROR_CODES = frozenset({"error", "yandex_unavailable", "token_rejected", "rate_limited", "bad_response", "timeout",
                         "not_found", "forbidden", "not_indexed"})
STALE_DAYS = 7  # снимок старше: в админке помечен «устарел» (сбор остановлен или флаг выключен)


def enabled() -> bool:
    """Сбор популярных запросов включен (переменная окружения службы echo-token-health)."""
    return os.getenv("ECHO_WM_QUERIES", "") == "1"


class QueryError(Exception):
    pass


def clean_rows(raw: list) -> tuple[list, int]:
    """Строки ответа Яндекса -> (строки для записи, число отброшенных как похожие на ПДн). Запрос чистится как тема
    набора (strategy.clean: управляющие и невидимые знаки), пустой и длиннее MAX_QUERY отбрасывается (не обрезается:
    обрезанный запрос это другой запрос). Повтор запроса (после очистки) не пишется дважды. По убыванию показов."""
    out, seen, dropped = [], set(), 0
    for row in raw[:MAX_ROWS]:
        text = " ".join(st.clean(row["query"]).split())
        if not text or len(text) > MAX_QUERY:
            continue
        if pii.kinds(text):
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


def _connected(db: Session, client_id) -> bool:
    """Подключение Яндекса активно; строка подключения берется на чтение под блокировкой до конца транзакции: отзыв
    (connections.revoke, UPDATE этой строки) ждет записи снимка и стирает его, а записанный после отзыва снимок не
    ляжет (сборщик видит revoked)."""
    status = db.scalar(select(Connection.status).where(Connection.client_id == client_id,
                                                       Connection.provider == "yandex").with_for_update(read=True))
    return status == "active"


def _row(db: Session, client_id) -> WmQuery | None:
    return db.scalar(select(WmQuery).where(WmQuery.client_id == client_id).with_for_update())


def record(db: Session, client_id, host_id: str, got: dict, period: tuple[date, date], started: datetime) -> str:
    """Записать снимок. got: ответ yandex_api.webmaster_popular_queries. period: запрошенный период (если Яндекс
    своего не прислал). Запись ложится, только если подключение Яндекса активно и в базе нет попытки новее started.
    Возвращает итог: ok, empty, older (в базе попытка новее) или revoked (подключение отозвано). Не фиксирует
    транзакцию."""
    host = sh.norm_subject(host_id)
    rows, dropped = clean_rows(got.get("rows") or [])
    if not _connected(db, client_id):
        return "revoked"
    row = _row(db, client_id)
    if row is not None and row.attempted_at > started:
        return "older"
    status = "ok" if rows else "empty"
    values = {"host_id": host, "status": status, "error": None, "rows": rows if rows else None,
              "total": got.get("total"), "dropped_pii": dropped,
              "period_from": _day(got.get("date_from")) or period[0],
              "period_to": _day(got.get("date_to")) or period[1],
              "fetched_at": started, "attempted_at": started}
    if row is None:
        db.add(WmQuery(client_id=client_id, **values))
    else:
        for name, value in values.items():
            setattr(row, name, value)
    db.flush()
    return status


def record_error(db: Session, client_id, host_id: str, code: str, started: datetime) -> bool:
    """Сбор не удался: прежний снимок того же сайта и его дата остаются, строка получает status error и код из
    ERROR_CODES (иное становится error). Снимок другого сайта стирается: к новому сайту он не относится. Не
    фиксирует транзакцию. False: в базе попытка новее или подключение Яндекса не активно."""
    host = sh.norm_subject(host_id)
    code = code if code in ERROR_CODES else "error"
    if not _connected(db, client_id):
        return False  # после отключения строки нет и не появляется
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


def erase(db: Session, client_id) -> None:
    """Стереть снимок клиента (отключение Яндекса, connections.revoke). Не фиксирует транзакцию."""
    db.execute(delete(WmQuery).where(WmQuery.client_id == client_id))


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
    "not_indexed": "сайт еще не в поиске Яндекса",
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


def by_key(db: Session, client_id) -> dict | None:
    """Для стратегии: {"keys": ключ темы (strategy.topic_key) -> {"shows", "clicks", "queries", "top"}, "meta":
    период, дата и статус снимка} по запросам последнего снимка нынешнего сайта. Запросы с одним ключом (словоформы,
    город, «цена») складываются: клики только если они известны у всех. None: снимка нет (стратегия пишет
    «нет данных»)."""
    row, _why = _current(db, client_id)
    if row is None or row.status == "error" and not row.rows:
        return None
    keys: dict = {}
    for r in row.rows or []:
        key = st.topic_key(r["query"])
        if not key:
            continue
        agg = keys.setdefault(key, {"shows": 0, "clicks": 0, "queries": 0, "top": r["query"]})
        agg["shows"] += r["shows"]
        agg["clicks"] = None if agg["clicks"] is None or r.get("clicks") is None else agg["clicks"] + r["clicks"]
        agg["queries"] += 1
    return {"keys": keys, "meta": {"period_from": _iso(row.period_from), "period_to": _iso(row.period_to),
                                   "fetched_at": _iso(row.fetched_at), "status": row.status,
                                   "count": len(row.rows or [])}}
