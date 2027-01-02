"""Результаты работы Echo AI для Главной кабинета (Issue #865, пакет П3; решения 134, 864): GET /api/home/results.

Главная отвечает владельцу бизнеса на четыре вопроса: что Echo AI сделал за период, какой результат это принесло,
улучшаются ли показатели, что будет дальше. Подробное изучение чисел остается в «Аналитике» (решение 134): здесь
только сводка, собранная из уже сохраненного в базе. Сервисы не вызываются, ответ только читает.

Блоки ответа (docs/HOME-RESULTS.md):
- work: опубликовано статей за период (любой канал, по статье один раз; отдельно на сайте), статьи в поиске сейчас
  (Яндекс: состояние страницы в Вебмастере; Google: статья хоть раз показывалась в поиске по Search Console за первые
  7 или 28 дней после выхода), улучшено страниц (подтвержденные безопасные правки, решение 109);
- results: вклад статей за период (article_contribution.view, решение 864: только пришедшее через адреса наших
  статей, доля на своей основе) и показы и клики Яндекса по адресам статей (article_search_day, решение 154) только за
  окончательно прочитанные дни, с охватом «N из M дней»;
- history: статьи по месяцам с начала работы нарастающим итогом;
- done: последние выполненные работы периода (выход статьи, правка страницы, согласование плана);
- planned: обязательство текущего месяца пакета (#601), очередь утвержденных статей до выхода, статьи на доработке,
  правки, ждущие согласия клиента.

Правила (AGENTS.md, «Честность» и «Отчеты клиентам»): нет данных = None с причиной, не ноль; 0 только там, где это
факт базы (статей за период не вышло); Яндекс, Google и Метрика не складываются (разные методики); весь рост сайта
Echo AI не приписывается (вклад только по адресам статей, сайт отдельно); клиенты изолированы по client_id; в режиме
«поддержка» числа Google скрыты (решение 110). Даты работ по Москве, как у пакета услуги (service_package).
"""
from collections import Counter
from datetime import date, datetime, timedelta

from sqlalchemy import String, and_, cast, func, or_, select
from sqlalchemy.orm import Session

from echo_api import article_contribution, article_results, client_progress, metric_days, outlook, release_stop
from echo_api import connections as conns
from echo_api import service_package as sp
from echo_api.models import (
    Article,
    ArticleResult,
    ArticleSearchDay,
    Client,
    Publication,
    Site,
    SiteEdit,
    SiteEditSetting,
    Strategy,
    YandexQaDay,
    now,
)
from echo_api.publishing import service_publication
from echo_api.publishing.base import waits_page
from echo_api.site_health import MSK, gsc_closed

PERIODS = ("28", "90", "start")
DONE_LIMIT = 8  # строк «Выполненные работы»
QUEUE_LIMIT = 5  # строк очереди статей
HISTORY_MONTHS = 24  # месяцев в динамике с начала работы
OPEN_PUB = ("pending", "publishing", "unknown", "failed", "awaiting")
QUEUE_STATE = {"pending": "scheduled", "awaiting": "awaiting_merge"}  # остальные открытые: in_progress


def _queue_state(status: str, target: str | None) -> str:
    """Слияния ждет только канал «репозиторий сайта»; Тильда и блог на поддомене ждут страницу (Issue #620)."""
    return "in_progress" if status == "awaiting" and waits_page(target) else QUEUE_STATE.get(status, "in_progress")


class PeriodError(ValueError):
    pass


def _day(value: datetime) -> date:
    return value.astimezone(MSK).date()


def _bounds(period: str, today: date, start: date | None) -> tuple[date, date] | str:
    """Окно работ: последние 28 или 90 дней по сегодня включительно, «с начала»: с даты начала работы. Окно чисел
    вклада статей свое (кончается на LAG_DAYS раньше, данные сервисов окончательны с задержкой) и идет в results."""
    if period == "start":
        if start is None:
            return "start_unknown"
        if start > today:
            return "too_early"
        return start, today
    return today - timedelta(days=int(period) - 1), today


def _published(db: Session, client_id) -> list:
    """Вышедшие статьи клиента, не снятые: [(статья, канал, адрес, день выхода по Москве, заголовок)]."""
    rows = db.execute(
        select(Publication.article_id, Publication.channel, Publication.url, Publication.published_at, Article.title)
        .join(Article, Article.id == Publication.article_id)
        .where(Publication.client_id == client_id, Article.client_id == client_id,
               Publication.status == "published", Publication.published_at.is_not(None),
               Article.withdrawn_at.is_(None))
    ).all()
    return [(aid, ch, url, _day(at), title) for aid, ch, url, at, title in rows]


def _articles(pubs: list) -> dict:
    """По статье: первый день выхода (любой канал), дни выхода по каналам, каналы, адрес на сайте, заголовок."""
    out = {}
    for aid, ch, url, day, title in pubs:
        a = out.setdefault(aid, {"day": day, "days": {}, "channels": set(), "url": None, "title": title,
                                 "site_day": None})
        a["day"] = min(a["day"], day)
        a["days"][ch] = min(a["days"].get(ch, day), day)
        a["channels"].add(ch)
        if ch == "site":
            a["url"], a["site_day"] = url, day
    return out


def _work_published(arts: dict, span) -> dict:
    total = len(arts)
    if isinstance(span, str):
        return {"period": None, "site": None, "total": total}
    first, last = span
    # одно правило для обоих чисел: статья периода вышла в окне хотя бы в одном канале; «на сайте» это ее часть,
    # вышедшая в окне на сайт (статья в Telegram до окна и на сайте в окне идет в оба числа)
    inside = [a for a in arts.values() if _in_window(a, first, last)]
    site = sum(1 for a in inside if a["site_day"] is not None and first <= a["site_day"] <= last)
    return {"period": len(inside), "site": site, "total": total}


def _in_window(a: dict, first: date, last: date) -> bool:
    return any(first <= d <= last for d in a["days"].values())


def _window_day(a: dict, first: date, last: date) -> date:
    """Первый день выхода статьи внутри окна (в «Выполнено» строка ставится на него)."""
    return min(d for d in a["days"].values() if first <= d <= last)


def _yandex_gate(site: Site | None, conn) -> str | None:
    if conn is None or conn.status == "revoked":
        return "not_connected"
    if conn.status != "active":
        return "action_required"
    if site is None or not site.webmaster_host_id:
        return "no_site"
    return None


def _in_search(db: Session, client_id, site: Site | None, pages: list, hide_google: bool) -> dict:
    """Статьи на сайте в поиске сейчас. Яндекс: последнее состояние страницы по Вебмастеру (in_search из checked).
    Google: статья показывалась в поиске за первые 7 или 28 дней после выхода (shown из checked: отрезки, по которым
    Search Console ответил). Статья моложе MIN_AGE_DAYS у Google еще не проверена, это не «не показывалась»."""
    total = len(pages)
    ids = [p[0] for p in pages]
    rows = list(db.scalars(select(ArticleResult).where(ArticleResult.client_id == client_id,
                                                       ArticleResult.publication_id.in_(ids)))) if ids else []
    ycon = conns.get(db, client_id)
    yreason = _yandex_gate(site, ycon)
    yandex = {"status": "no_data", "reason": yreason, "in_search": None, "checked": None, "total": total,
              "checked_at": None, "source": article_results.ORIGIN[article_results.SOURCE_INDEX]}
    if total == 0:
        yandex["reason"] = "no_articles"
    elif yreason is None:
        idx = [r for r in rows if r.source == article_results.SOURCE_INDEX and r.status == "ok"]
        if idx:
            yandex.update(status="ok", reason=None, checked=len(idx),
                          in_search=sum(1 for r in idx if r.state == "in_search"),
                          checked_at=max(r.fetched_at for r in idx).isoformat())
        else:
            yandex["reason"] = "not_checked_yet"
    gcon = conns.get(db, client_id, provider=conns.GOOGLE)
    greason = gsc_closed(site, gcon)
    google = {"status": "no_data", "reason": greason, "shown": None, "checked": None, "total": total,
              "source": article_results.ORIGIN[article_results.SOURCE_GOOGLE]}
    if total == 0:
        google["reason"] = "no_articles"
    elif greason is None:
        subject = site.gsc_site_url
        seen: dict = {}
        for r in rows:
            if r.source != article_results.SOURCE_GOOGLE or r.span not in ("after7", "after28") or r.subject != subject:
                continue
            if r.status == "ok":
                seen[r.publication_id] = seen.get(r.publication_id, False) or (r.impressions or 0) > 0
            elif r.status == "no_rows":
                seen.setdefault(r.publication_id, False)
        if seen:
            google.update(status="ok", reason=None, checked=len(seen), shown=sum(1 for v in seen.values() if v))
        else:
            google["reason"] = "not_checked_yet"
    if hide_google and google["status"] == "ok":
        google.update(status="no_data", reason="support_hidden", shown=None, checked=None)
    return {"yandex": yandex, "google": google}


def _improved(db: Session, client_id, site: Site | None, span) -> dict:
    """Подтвержденные правки страниц сайта (безопасная правка WordPress, решение 109): по странице один раз.
    Правка выключена или недоступна: причина, а не ноль. Откаченная правка и ушедшая статья (site_retire) улучшением
    не считаются."""
    body = {"status": "no_data", "reason": None, "period": None, "total": None}
    if site is None:
        body["reason"] = "site_missing"
        return body
    page = func.coalesce(cast(SiteEdit.publication_id, String), SiteEdit.post_url)  # у старой записи публикации нет
    edits = db.execute(select(page, SiteEdit.verified_at)
                       .where(SiteEdit.client_id == client_id, SiteEdit.status == "verified",
                              SiteEdit.verified_at.is_not(None), SiteEdit.retire.is_(None))).all()
    setting = db.scalar(select(SiteEditSetting.enabled).where(SiteEditSetting.client_id == client_id,
                                                              SiteEditSetting.site_id == site.id))
    if not edits and not setting:
        body["reason"] = "not_enabled" if site.engine == "wordpress" else "not_available"
        return body
    body.update(status="ok", total=len({pid for pid, _ in edits}))
    if isinstance(span, str):
        body["reason"] = span
        return body
    body["period"] = len({pid for pid, at in edits if span[0] <= _day(at) <= span[1]})
    return body


def _yandex_clicks(db: Session, client_id, site: Site | None, pages: list, span) -> dict:
    """Показы и клики Яндекса по адресам статей за окно чисел (решение 154): только окончательно прочитанные дни
    (read_age не меньше порога), охват «days из days_total». Сбор выключен или порог не задан: причина."""
    body = {"status": "no_data", "reason": None, "impressions": None, "clicks": None, "days": None,
            "days_total": None, "from": None, "to": None,
            "source": article_results.ORIGIN[article_results.SOURCE_YANDEX]}
    gate = _yandex_gate(site, conns.get(db, client_id))
    if gate is None and not (article_results.yandex_enabled() and article_results.search_was_read(db, client_id)):
        gate = "not_collected"
    limit = article_results.final_days(db, client_id)
    if gate is None and limit is None:
        gate = "threshold_unset"
    if gate is None and not pages:
        gate = "no_articles"
    if gate is None and isinstance(span, str):
        gate = span
    if gate is not None:
        body["reason"] = gate
        return body
    first, last = span
    body.update({"from": first.isoformat(), "to": last.isoformat(), "days_total": (last - first).days + 1})
    final = set(db.scalars(select(YandexQaDay.day).where(YandexQaDay.client_id == client_id,
                                                         YandexQaDay.day >= first, YandexQaDay.day <= last,
                                                         YandexQaDay.read_age >= limit)))
    body["days"] = len(final)
    if not final:
        body["reason"] = "not_final_yet"
        return body
    ids = [p[0] for p in pages]
    shows = clicks = 0
    for d, s, c in db.execute(select(ArticleSearchDay.day, ArticleSearchDay.impressions, ArticleSearchDay.clicks)
                              .where(ArticleSearchDay.client_id == client_id,
                                     ArticleSearchDay.publication_id.in_(ids),
                                     ArticleSearchDay.day >= first, ArticleSearchDay.day <= last)):
        if d in final:
            shows += s
            clicks += c
    body.update(status="ok" if len(final) == body["days_total"] else "partial", impressions=shows, clicks=clicks)
    return body


def _history(arts: dict, start: date | None, today: date) -> list:
    """Статьи по месяцам (по Москве) с месяца начала работы, а без него с месяца первой статьи; нарастающий итог.
    До начала работы вышедшее идет в первый месяц как «до начала»: не теряется и не выдается за работу периода."""
    days = sorted(a["day"] for a in arts.values())
    first = start or (days[0] if days else None)
    if first is None or (first.year, first.month) > (today.year, today.month):
        return []  # работа еще не началась (service_package разрешает дату начала в будущем): пути с начала нет
    months = []
    y, m = first.year, first.month
    while (y, m) <= (today.year, today.month):
        months.append((y, m))
        m += 1
        if m > 12:
            y, m = y + 1, 1
    months = months[-HISTORY_MONTHS:]
    by = Counter((d.year, d.month) for d in days)
    before = sum(1 for d in days if (d.year, d.month) < months[0])
    out, cum = [], before
    for i, (y, m) in enumerate(months):
        cum += by[(y, m)]
        out.append({"month": "%04d-%02d" % (y, m), "published": by[(y, m)], "cumulative": cum,
                    "before": before if i == 0 and before else None})
    return out


def _done(db: Session, client_id, site: Site | None, arts: dict, span) -> tuple[list, int]:
    """Выполненные работы периода новыми первыми: выход статьи, правка страницы, согласование плана месяца."""
    if isinstance(span, str):
        return [], 0
    first, last = span
    items = []
    for a in arts.values():
        if _in_window(a, first, last):
            items.append({"kind": "published", "day": _window_day(a, first, last).isoformat(), "title": a["title"],
                          "url": a["url"], "channels": sorted(a["channels"])})
    titles = {}
    for pid, at, field, url in db.execute(select(SiteEdit.publication_id, SiteEdit.verified_at, SiteEdit.field,
                                                SiteEdit.post_url)
                                     .where(SiteEdit.client_id == client_id, SiteEdit.status == "verified",
                                            SiteEdit.verified_at.is_not(None))):
        if not first <= _day(at) <= last:
            continue
        if pid is not None and pid not in titles:
            titles[pid] = db.scalar(select(Article.title).join(Publication, Publication.article_id == Article.id)
                                    .where(Publication.id == pid, Publication.client_id == client_id))
        items.append({"kind": "improved", "day": _day(at).isoformat(), "field": field,
                      "title": url if pid is None else titles[pid]})  # у старой записи сайта статьи в Echo AI нет
    if site is not None:
        for at, version in db.execute(select(Strategy.approved_at, Strategy.version)
                                      .where(Strategy.client_id == client_id, Strategy.site_id == site.id,
                                             Strategy.approved_at.is_not(None))):
            if first <= _day(at) <= last:
                items.append({"kind": "plan_approved", "day": _day(at).isoformat(), "version": version})
    items.sort(key=lambda i: (i["day"], i["kind"], i.get("title") or ""), reverse=True)
    return items[:DONE_LIMIT], len(items)


def _planned(db: Session, client_id, today: date) -> dict:
    """Что будет дальше: обязательство текущего месяца пакета, статьи до выхода на сайт (утвержденные и те, что выйдут
    без решения клиента, решение 1277), статьи на доработке у Echo AI, правки страниц, ждущие согласия клиента."""
    month = None
    pkg = sp.open_package(db, client_id)
    if pkg is not None:
        for m in sp.view(db, pkg, at=today)["months"]:
            if m["state"] == "current":
                month = {"from": m["from"], "to": m["to"], "due": m["due"], "published": m["published"],
                         "remaining": None if m["due"] is None or m["published"] is None
                         else max(0, m["due"] - m["published"])}
    t0 = now()
    auto = service_publication.automatic_ids(db, client_id, t0)
    rows = db.execute(
        select(Article.title, Article.publish_after, Publication)
        .join(Publication, Publication.article_id == Article.id)
        .where(Article.client_id == client_id, Publication.client_id == client_id, Publication.channel == "site",
               or_(Article.status == "approved", and_(Article.status == "in_review", Article.id.in_(auto))),
               Article.withdrawn_at.is_(None), Publication.status.in_(OPEN_PUB))
        # тот же порядок, в котором статьи берет публикатор (publishing/publisher.py)
        .order_by(func.coalesce(Article.publish_after, Article.approved_at), Article.created_at, Article.title)
    ).all()
    held = [client_progress.held_by_numbers(pub, after, t0) for _, after, pub in rows]
    client = db.get(Client, client_id) if rows else None
    stopped = release_stop.reason(db, client, t0) if client is not None else None
    waits = client is not None and any(held) and client_progress.numbers_wait(db, client, t0)
    queue = [{"title": t, "state": _queue_state(pub.status, pub.target),
              "after": _day(after).isoformat() if after is not None else None, "waits_numbers": waits and h,
              "stopped": stopped if release_stop.concerns(pub) else None}
             for (t, after, pub), h in zip(rows, held, strict=True)]
    revising = db.scalar(select(func.count()).select_from(Article).where(
        Article.client_id == client_id, Article.status == "revision_requested", Article.withdrawn_at.is_(None)))
    edits = db.scalar(select(func.count()).select_from(SiteEdit).where(
        SiteEdit.client_id == client_id, SiteEdit.status == "proposed", SiteEdit.expires_at > now(),
        # старые записи согласует сотрудник, а свои предложения page_improve отправляет сам: клиента они не ждут
        SiteEdit.publication_id.is_not(None), ~SiteEdit.auto))
    return {"month": month, "package": pkg is not None, "queue": queue[:QUEUE_LIMIT], "queue_total": len(queue),
            "revising": revising, "edits_waiting": edits}


def view(db: Session, client_id, period: str, hide_google: bool = False, today: date | None = None) -> dict:
    """Ответ GET /api/home/results. today: день по Москве (тесты задают явно)."""
    if period not in PERIODS:
        raise PeriodError("bad_period")
    today = today or now().astimezone(MSK).date()
    site = db.scalar(select(Site).where(Site.client_id == client_id))
    start = metric_days.start_date(db, client_id)
    span = _bounds(period, today, start)
    arts = _articles(_published(db, client_id))
    pages = article_results.site_pages(db, client_id, limit=None)
    contribution = article_contribution.view(db, client_id, period, hide_google=hide_google, today=today)
    cspan = article_contribution.bounds(period, today, start)
    done, done_total = _done(db, client_id, site, arts, span)
    return {
        "period": period,
        "from": span[0].isoformat() if not isinstance(span, str) else None,
        "to": span[1].isoformat() if not isinstance(span, str) else None,
        "reason": span if isinstance(span, str) else None,
        "started_on": start.isoformat() if start else None,
        "today": today.isoformat(),
        "work": {"published": _work_published(arts, span),
                 "in_search": _in_search(db, client_id, site, pages, hide_google),
                 "improved": _improved(db, client_id, site, span)},
        "results": {"articles": contribution,
                    "yandex": _yandex_clicks(db, client_id, site, pages, cspan)},
        "history": _history(arts, start, today),
        "done": done,
        "done_total": done_total,
        "planned": _planned(db, client_id, today),
        "google_hidden": hide_google,
        "outlook": outlook.view(db, client_id, today)["text"],
    }
