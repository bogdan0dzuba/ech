"""Итог за две недели: что проверили, что поняли, что делать дальше (Issue #861, #862, docs/LEARNING-CYCLE.md).

Считается при чтении из сохраненного: дней проверки страниц (page_watch_day), последней проверки ссылок (page_trials) и
последней сборки стратегии. Своей таблицы нет: прошедшие дни задним числом не меняются, а советы всегда по состоянию на
сейчас. Сервисы не вызываются, модуль ничего не пишет и ничего сам не включает.

Правила:
- периоды общие для всех: по 14 дней от понедельника ANCHOR, показываем последний закончившийся;
- «прочитана» как в page_trials: Google страницу открыл, взял он ее в индекс или нет;
- на краю периода проверено меньше SEEN_MIN процентов карты: «нет данных», а не рост или падение;
- вывод о ссылках дает только проверка с контрольной группой. Рост числа прочитанных страниц это наблюдение;
- числа Google: поддержка блок не видит, он стирается вместе с днями и проверками (решение 110). Выводы остаются на
  сервере: в задание автору и в ech-content они не уходят."""
from datetime import date, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from echo_api import page_trials
from echo_api.models import PageWatch, PageWatchDay, Site, Strategy
from echo_api.page_watch_gate import holds

ANCHOR = date(2026, 1, 5)  # понедельник
DAYS = 14
EDGE = timedelta(days=3)  # проход суточный: край периода это последний проход не дальше трех дней от него
SEEN_MIN = 80
PACE_MAX = 4  # новых статей за две недели, пока Google читает сайт плохо (план, показанный Кате 22.12.2026)


def period(today: date) -> tuple[date, date]:
    """(первый, последний день) последних закончившихся двух недель."""
    start = ANCHOR + timedelta(days=DAYS * ((today - ANCHOR).days // DAYS - 1))
    return start, start + timedelta(days=DAYS - 1)


def _edge(db: Session, client_id, last: date) -> PageWatchDay | None:
    row = db.scalar(select(PageWatchDay).where(
        PageWatchDay.client_id == client_id, PageWatchDay.day <= last, PageWatchDay.day > last - EDGE)
        .order_by(PageWatchDay.day.desc()).limit(1))
    if row is None or not row.total or row.checked * 100 < SEEN_MIN * row.total:
        return None
    return row


def _numbers(row: PageWatchDay) -> dict:
    unread = (*page_trials.UNREAD, page_trials.UNCLEAR)
    return {"day": row.day.isoformat(), "read": sum(n for b, n in row.buckets.items() if b not in unread),
            "indexed": row.indexed, "checked": row.checked, "total": row.total}


def _links(trial: dict | None) -> str | None:
    """Что делать со ссылками по блоку проверки (page_trials.view)."""
    if trial is None:
        return None
    if trial["running"] is not None:
        return "links_wait"
    can_start = "links_start" if trial["can_start"] else None
    last = trial["last"]
    if last is None:
        return can_start
    if last["result"] == "not_proven" and last["control"]["read"] * 2 >= last["control"]["pages"]:
        return "google_back"  # читает и страницы без ссылок: дело было не в них
    return {"helped": "links_on", "worse": "links_stop", "not_proven": "links_unproven",
            "no_data": can_start and "links_again"}[last["result"]]


def _topics(db: Session, client_id) -> dict | None:
    """Сколько групп тем подняли и опустили результаты статей и страниц в последней сборке стратегии этого сайта."""
    row = db.execute(select(Strategy.result, Strategy.built_at).join(Site, Site.id == Strategy.site_id).where(
        Strategy.client_id == client_id, Site.client_id == client_id, Strategy.site_url == Site.url)
        .order_by(Strategy.version.desc()).limit(1)).first()
    if row is None:
        return None
    articles, pages = ((row[0].get(k) or {}).get("groups") or {} for k in ("article_feedback", "page_feedback"))
    return {"at": row[1].isoformat(), "lowered": articles.get("silent", 0),
            "raised": sum(g.get(v, 0) for g in (articles, pages) for v in ("leads", "visits"))}


def view(db: Session, row: PageWatch, trial: dict | None, at: datetime) -> dict:
    """Блок cycle ответа GET /api/site/page-watch. trial: блок проверки ссылок того же ответа."""
    start, end = period(at.date())
    first, last = _edge(db, row.client_id, start - timedelta(days=1)), _edge(db, row.client_id, end)
    before = after = pace = None
    links = _links(trial)
    if first is not None and last is not None:
        before, after = _numbers(first), _numbers(last)
        # доли хватает: совет не нужен; стоит запрет: новые статьи и так не выходят, экран говорит об этом выше
        if row.gate_reason == "low" and not holds(row, at):
            if links in ("links_start", "links_wait", "links_again"):
                pace = 0  # сначала узнать, помогает ли прием; проверку начать нельзя (мало страниц): темп по росту
            elif last.total >= first.total:  # из карты убрали страницы: разность ничего не говорит о новых прочтениях
                late = first.total - first.checked  # в начале не проверены: могли быть прочитаны и раньше, это не рост
                pace = max(1 if links == "google_back" else 0, min(PACE_MAX, after["read"] - before["read"] - late))
    return {"from": start.isoformat(), "to": end.isoformat(), "before": before, "after": after,
            "topics": _topics(db, row.client_id), "links": links, "pace": pace}
