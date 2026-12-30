"""Карточка статьи для раздела «Статьи» кабинета: GET /api/articles/{id}/card (Issue #865, пакет П4, решение 883).

Одна статья на одном экране по запросу клиента: когда вышла, в поиске ли, показы, переходы и позиция по системам,
визиты и цели по периодам, история изменений, что можно улучшить. Ничего не считает заново и не обращается к
сервисам: собирает уже сохраненное из
- результатов по статье (article_results.build_view: четыре отрезка Google, два отрезка Яндекса, индексация);
- снимков вклада статей (article_contribution: показы, клики, визиты и заявки за 28, 90 дней и с начала работы);
- журнала действий по клиенту (audit_log: получена, утверждена, правки текста, снята);
- правил улучшения статей (article_opportunities.decide, PR 869).

Правила честности (AGENTS.md, «Отчеты клиентам», решения 110, 126, 148, 864):
- нет данных не ноль: у каждого блока свой статус и причина, число None остается None;
- Яндекс и Google не складываются, у каждой системы свой источник и свои даты;
- визиты, цели и показы Google хранятся снимками по периодам (28, 90, с начала): они отвечают «что принесла статья за
  период», а числа результатов отвечают «что было в первые 7 и 28 дней после выхода»; экран подписывает обе основы;
- рекомендации: правила получают те же сохраненные числа, что недельный разбор статей (article_review), за два соседних
  окна по 28 дней; `inputs` говорит, видели они числа (`numbers`) или только возраст статьи (`age_only`). В режиме
  «поддержка» вывод считается без Google;
- улучшений после выхода журнал не хранит (хранение карточек и правок #860): `optimizations.status = none_recorded`,
  а не «правок не было»;
- режим «поддержка»: числа Google скрыты (решение 110), статусы остаются;
- читателей (время, прокрутка, дочтения) здесь нет: их показывает отдельный блок (#858), поле `reading` отдает
  «еще не собирается», чтобы место было занято честно.
Клиент берется из сессии, чужая статья отвечает как несуществующая."""
from datetime import date, datetime
from uuid import UUID

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from echo_api import article_contribution as ac
from echo_api import article_opportunities as ao
from echo_api import article_results as ar
from echo_api import article_review, lead_goals, metric_days
from echo_api import connections as conns
from echo_api import site_health as sh
from echo_api.models import (
    Article,
    ArticleWindow,
    ArticleWindowPage,
    AuditLog,
    Publication,
    Site,
    now,
)
from echo_api.publishing.service_publication import BY_CLIENT

PERIODS = ("28", "90", "start")
HISTORY_LIMIT = 30
# События журнала, понятные клиенту. Техническое (публикация в сомнении, повторы) не показываем: клиенту нечего делать.
HISTORY_ACTIONS = {
    "article_imported": "Статья подготовлена",
    "article_content_changed": "Текст статьи обновлен",
    "article_approved": "Статья утверждена",
    "article_service_approved": "Статья принята автоматически: без вашего решения",
    "article_restore_waits": "После восстановления данных статья ждет вашего решения",
    "article_service_returned": "Автоматическое принятие выключено: статья ждет вашего решения",
    "article_revision_requested": "Попросили правки",
    "article_rejected": "Статья отклонена",
    "article_withdrawn": "Статья снята с публикации",
    "article_readmitted": "Статья снова допущена после снятия",
    "draft_rewritten": "Текст статьи переделан по просьбе в кабинете",
    "draft_version_chosen": "В кабинете выбрали другую версию текста статьи",
    "draft_kept": "Новый вариант текста отклонен, прежний оставлен",
    "picture_prompt_saved": "Промпт картинки сохранен в кабинете",
    "draft_picture_drawn": "Картинка статьи нарисована по описанию в кабинете",
    "draft_picture_chosen": "В кабинете выбрали другую картинку статьи",
}
CHANNEL_TITLE = {"site": "Сайт"}


def _iso(value) -> str | None:
    return value.isoformat() if value is not None else None


def _history(db: Session, client_id, article: Article, pubs: list[Publication]) -> list[dict]:
    """Хронология: события журнала по статье и даты выхода по каналам, новые первыми. Без имен людей и текстов."""
    rows = db.scalars(
        select(AuditLog)
        .where(AuditLog.client_id == client_id, AuditLog.object_id == str(article.id),
               AuditLog.action.in_(tuple(HISTORY_ACTIONS)),
               # переделка поста и промпт его картинки это не события статьи
               or_(AuditLog.action.not_in((*BY_CLIENT, "picture_prompt_saved")),
                   AuditLog.detail["channel"].as_string() == "site"))
        .order_by(AuditLog.created_at.desc(), AuditLog.id.desc()).limit(HISTORY_LIMIT)).all()
    items = []
    out = any(p.channel == "site" and p.status == "published" for p in pubs)
    for r in rows:
        text = HISTORY_ACTIONS[r.action]
        if r.action == "article_restore_waits" and (r.detail or {}).get("accepted"):
            if out:  # вышедшую импорт не меняет: новой версии на согласование не будет
                continue
            text = "После восстановления данных новую версию статьи утверждаете вы"  # принятая выходит сама
        if r.action == "article_content_changed" and (r.detail or {}).get("approval_reset"):
            text += ", прежнее согласие сброшено"
        items.append({"at": _iso(r.created_at), "kind": r.action,
                      "by": "client" if r.actor_role == "client" else "echo", "text": text})
    for p in pubs:
        if p.status == "published" and p.published_at is not None:
            items.append({"at": _iso(p.published_at), "kind": "published", "by": "echo",
                          "text": "Вышла: %s" % CHANNEL_TITLE.get(p.channel, p.channel)})
    items.sort(key=lambda i: i["at"] or "", reverse=True)
    return items[:HISTORY_LIMIT]


def _period(db: Session, client_id, pid, url: str | None, published_on: date | None,
            published_at: datetime | None, period: str, site: Site | None, gconn, yconn,
            pages: list, today: date, hide_google: bool, start: date | None) -> dict:
    """Числа одной статьи за период по двум источникам. Основа и подпись те же, что у вклада статей (решение 864)."""
    span = ac.bounds(period, today, start)
    if isinstance(span, str):
        reason = {"start_unknown": "start_unknown", "too_early": "too_early"}.get(span, span)
        return {"period": period, "from": None, "to": None, "reason": reason,
                "google": {"status": "no_data", "reason": reason}, "metrika": {"status": "no_data", "reason": reason}}
    win = ac.pages_in(pages, span[1])
    rows = {r.source: r for r in db.scalars(select(ArticleWindow).where(ArticleWindow.client_id == client_id,
                                                                         ArticleWindow.period == period))}
    mine = [r for r in db.scalars(select(ArticleWindowPage).where(
        ArticleWindowPage.client_id == client_id, ArticleWindowPage.period == period,
        ArticleWindowPage.publication_id == pid))]
    lead_ids = lead_goals.chosen(site) if site is not None else []
    leads_set = lead_goals.fingerprint(lead_ids) if lead_ids else None
    g_reason = sh.gsc_closed(site, gconn)
    if g_reason is None and (span[1] - span[0]).days + 1 > ac.GSC_MAX_DAYS:
        g_reason = "start_before_history"
    after_period = published_on is None or published_on > span[1]
    blocks = {}
    for source, subject, gate in (
            ("google_search", site.gsc_site_url if site else None, g_reason),
            ("metrika", str(site.metrika_counter_id or "") if site else None, ac._metrika_gate(site, yconn))):
        if after_period and gate is None:
            gate = "published_after_period"  # к последнему дню периода статьи еще не было: ноль ей не приписываем
        row = rows.get(source)
        own = [p for p in mine if p.source == source]
        if gate is None and source == "google_search" and not ac.in_property(subject, url):
            gate = "other_site"  # адрес статьи не входит в выбранный сайт Search Console: Google о ней здесь не скажет
        if gate is None and row is not None and row.fetched_at is not None and not own and published_on is not None:
            # нулевых строк сборщик не пишет: «нет строки» это ноль только у статьи, которая была в снимке. Статья,
            # вышедшая после снимка или не входившая в его набор, получает «нет данных», а не ноль (приемка PR 883)
            if published_on > row.day_to:
                gate = "published_after_period"
            elif published_at is not None and published_at > row.fetched_at:
                gate = "not_collected_yet"  # статья вышла уже после снимка: в его наборе ее не было
            elif ac.shares_address(pages, pid, row.day_to):
                gate = "shared_address"  # тот же адрес у другой публикации: числа посчитаны у нее (Issue #928)
        b = ac._block(source, rows.get(source), subject, gate, win, today,
                      [p for p in mine if p.source == source], leads_set)
        if source == "google_search" and hide_google:
            b = dict(b, status="no_data", reason="support_hidden", values={k: None for k in b["values"]},
                     site={k: None for k in b["site"]}, share={k: None for k in b["share"]})
        blocks[source] = {k: b[k] for k in ("source", "status", "reason", "from", "to", "fetched_at", "stale",
                                           "values", "site", "share", "last_error")}
        if "unnamed" in b:
            blocks[source]["unnamed"] = b["unnamed"]
        if "leads_reason" in b:
            blocks[source]["leads_reason"] = b["leads_reason"]
    first = next((b["from"] for b in blocks.values() if b["from"]), None)
    last = next((b["to"] for b in blocks.values() if b["to"]), None)
    return {"period": period, "from": first or span[0].isoformat(), "to": last or span[1].isoformat(), "reason": None,
            "google": blocks["google_search"], "metrika": blocks["metrika"]}


def _recommendation(db: Session, client_id, article: Article, pub_id, age: int | None, withdrawn: bool, today: date,
                    hide_google: bool) -> dict:
    """Вывод правил улучшения. pub_id: вышедшая на сайт публикация или None. Правила получают сохраненные числа
    (article_review.Inputs): inputs = numbers; чисел нет или статья не вышла: только возраст и охват, age_only."""
    card = article_review.for_card(db, client_id, pub_id, age, today, hide_google) if pub_id and not withdrawn else None
    if card is None:
        card = dict(ao.decide(ao.ArticleInput(subject=str(article.id), age_days=age,
                                              coverage=ao.Coverage(withdrawn=withdrawn))), inputs="age_only")
    return {k: card[k] for k in ("inputs", "rules_version", "status", "status_text", "situation_text", "reason",
                                 "action", "competing", "limitations")}


def build(db: Session, client_id, article_id: UUID, hide_google: bool = False,
          today: date | None = None) -> dict | None:
    """Ответ GET /api/articles/{id}/card или None (нет такой статьи у этого клиента)."""
    today = today or now().date()
    article = db.scalar(select(Article).where(Article.id == article_id, Article.client_id == client_id))
    if article is None:
        return None
    pubs = list(db.scalars(select(Publication).where(Publication.client_id == client_id,
                                                     Publication.article_id == article.id)
                           .order_by(Publication.channel)))
    withdrawn = article.withdrawn_at is not None
    site_pub = next((p for p in pubs if p.channel == "site"), None)
    out_pubs = [{"channel": p.channel, "title": CHANNEL_TITLE.get(p.channel, p.channel),
                 "url": p.url if p.status == "published" else None, "published_at": _iso(p.published_at),
                 "status": p.status}
                for p in pubs if p.status == "published"]
    on_site = site_pub is not None and site_pub.status == "published" and site_pub.published_at is not None
    published_on = ar._published_day(site_pub.published_at) if on_site else None
    age = (today - published_on).days if published_on else None
    card = {"article_id": str(article.id), "title": article.title, "status": article.status,
            "withdrawn": withdrawn, "published": out_pubs, "published_on": _iso(published_on), "age_days": age,
            "url": site_pub.url if on_site else None}

    # результаты: берем статью из общего ответа, он уже скрывает Google в режиме поддержки
    view = ar.build_view(db, client_id, today, hide_google=hide_google)
    item = next((i for i in view["items"] if i["article_id"] == str(article.id)), None)
    if not on_site:
        why = "not_published"
    elif withdrawn:
        why = "withdrawn"
    elif item is None:
        why = "not_in_collection"  # дальше потолка сбора Search Console или без адреса: числа не собираются
    else:
        why = None
    card["results"] = {"google": view["google"], "yandex": view["yandex"], "min_age_days": view["min_age_days"],
                       "reason": why, "item": item}

    site = db.scalar(select(Site).where(Site.client_id == client_id))
    periods = {}
    if why is None and site_pub is not None:
        pages = ar.site_pages(db, client_id)
        start = metric_days.start_date(db, client_id)
        gconn = conns.get(db, client_id, provider=conns.GOOGLE)
        yconn = conns.get(db, client_id)
        periods = {p: _period(db, client_id, site_pub.id, site_pub.url, published_on, site_pub.published_at, p, site,
                              gconn, yconn,
                              pages, today,
                              hide_google, start if p == "start" else None) for p in PERIODS}
    card["periods"] = periods
    card["history"] = _history(db, client_id, article, pubs)
    card["recommendation"] = _recommendation(db, client_id, article, site_pub.id if on_site else None, age, withdrawn,
                                              today, hide_google)
    # улучшения после выхода журнал не хранит (#860): не «не было», а «не записано»
    card["optimizations"] = {"status": "none_recorded", "items": []}
    # читатели: время, прокрутка, дочтения (#858) пока не собираются
    card["reading"] = {"status": "not_collected"}
    return card
