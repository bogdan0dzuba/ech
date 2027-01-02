"""Чего обычно ждать к 30, 60 и 90 дню: одна строка для «Обзора» и отчета за месяц (Issue #2203, docs/HOME-RESULTS.md).

Только чтение. Срок считается от первой вышедшей на сайт статьи. Факт важнее срока: если люди из поиска уже приходят
или статьи видны в поиске Яндекса, строка говорит об этом, а не о том, что еще рано. Обещаний и сообщений об отставании
клиенту нет; behind это признак только для команды. Данные Google не читаются: строка сохраняется в общей части отчета
и видна в режиме поддержки (решение 110).
"""
from datetime import date, datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from echo_api import article_results, lead_goals, service_hold, work_access
from echo_api import connections as conns
from echo_api.models import ArticleDay, ArticleDayPage, ArticleResult, Client, ServicePackage, Site, now
from echo_api.site_health import MSK

BEHIND_AFTER = 90  # дней с первой статьи, после которых без людей из поиска разбирается команда
# состояния work_access.project_state, при которых работа стоит, когда проверка оплаты включена (work_access.enforcing).
# Пока она только наблюдает, статьи выходят и без тарифа или оплаты, и об остановке не говорим. Без вышедших статей
# «не подключено» и «ждем» не остановка: работа еще не начиналась
STOPPED = ("paused", "completed")
NOT_RUNNING = ("setup", "awaiting_payment", "scheduled")

STOPPED_TEXT = "Сейчас работа по сайту остановлена, поэтому сроки не называем."


def _plural(n: int, one: str, few: str, many: str) -> str:
    if n % 10 == 1 and n % 100 != 11:
        return one
    return few if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14 else many


def _expect(days: int) -> str:
    if days < 30:
        return "Обычно в первый месяц поиск только находит статьи, людей из поиска может еще не быть."
    if days < 60:
        return "Обычно на второй месяц статьи начинают показываться в поиске."
    if days <= BEHIND_AFTER:
        return "Обычно на третий месяц могут появиться первые переходы из поиска, иногда обращения."
    return "Обычно после трех месяцев из поиска могут приходить обращения."


def text(days: int | None, articles: int, *, visits: int = 0, leads: bool = False, shown: int = 0,
         stopped: bool = False, measured: bool = True) -> str:
    """days: дней с первой статьи на сайте, None: статей нет. visits: визиты из поиска через статьи (не меньше),
    leads: через статьи есть заявки, shown: статей видно в поиске Яндекса, measured: числа визитов вообще собираются."""
    if days is None:
        return "Статей на сайте пока нет. " + (STOPPED_TEXT if stopped else "Сроки считаем с первой вышедшей статьи.")
    ran = ("Первая статья только что вышла" if days == 0 else
           f"Статьи выходят {days} {_plural(days, 'день', 'дня', 'дней')}" if not stopped else
           f"Первая статья вышла {days} {_plural(days, 'день', 'дня', 'дней')} назад")
    head = f"{ran}, статей на сайте: {articles}."
    if visits > 0 or leads:
        parts = [head]
        if visits > 0:
            parts.append(f"Из поиска через статьи уже приходили люди: визитов за все время не меньше {visits}.")
        if leads:
            parts.append("Через статьи уже есть заявки.")
        if stopped:
            parts.append(STOPPED_TEXT)
        elif not leads:
            parts.append("Дальше обычно могут появляться обращения.")
        return " ".join(parts)
    seen = ""
    if shown > 0:
        seen = f"{shown} {_plural(shown, 'статья уже видна', 'статьи уже видны', 'статей уже видны')} в поиске Яндекса."
    if stopped:
        tail = [seen, STOPPED_TEXT]
    elif seen:
        tail = [seen, "Дальше обычно могут появиться первые переходы из поиска."]
    else:
        tail = [_expect(days), "" if measured or days < 30 else "Сколько людей пришло из поиска: нет данных."]
    return " ".join(p for p in (head, *tail) if p)


def _stopped(db: Session, client: Client, day: date, started: bool) -> bool:
    """Стояла ли работа на день day. Отчет за месяц собирается позже конца месяца: то, что остановили уже после него,
    в строку на конец месяца не попадает."""
    if any(at is not None and _day(at) <= day for at in (client.publishing_paused_at, client.site_off_at)):
        return True
    current = day >= now().astimezone(MSK).date()
    if current and service_hold.is_held(db, client.id, service_hold.LIGHT):
        return True
    if not work_access.enforcing():
        return False
    if current:
        state = work_access.project_state(db, client.id)
        return state in STOPPED or (started and state in NOT_RUNNING)
    # прошедший день: тариф закончился к нему и нового нет
    packages = list(db.execute(select(ServicePackage.closed_at, ServicePackage.closed_reason)
                               .where(ServicePackage.client_id == client.id)))
    ended = any(reason == "ended" and at is not None and _day(at) <= day for at, reason in packages)
    return ended and not any(at is None for at, _ in packages)


def _day(value: datetime) -> date:
    return value.astimezone(MSK).date()


def view(db: Session, client_id, today: date) -> dict:
    """{text, days, behind} на день today по Москве (в отчете за месяц это последний день месяца)."""
    client = db.get(Client, client_id)
    pages = [p for p in article_results.site_pages(db, client_id, limit=None) if p[2] <= today]
    stopped = client is not None and _stopped(db, client, today, bool(pages))
    if not pages:
        return {"text": text(None, 0, stopped=stopped), "days": None, "behind": False}
    first = min(p[2] for p in pages)
    days = (today - first).days
    ids = [p[0] for p in pages]
    site = db.scalar(select(Site).where(Site.client_id == client_id))
    mine = (ArticleDayPage.client_id == client_id, ArticleDayPage.source == "metrika",
            ArticleDayPage.publication_id.in_(ids), ArticleDayPage.day >= first, ArticleDayPage.day <= today)
    visits = int(db.scalar(select(func.coalesce(func.sum(ArticleDayPage.visits), 0)).where(*mine)) or 0)
    # заявки только по нынешним целям: дни, прочитанные с другим набором, считали другое
    goals = lead_goals.chosen(site) if site is not None else []
    leads = bool(goals) and db.scalar(
        select(ArticleDayPage.publication_id)
        .join(ArticleDay, (ArticleDay.client_id == ArticleDayPage.client_id)
              & (ArticleDay.source == ArticleDayPage.source) & (ArticleDay.day == ArticleDayPage.day))
        .where(*mine, ArticleDayPage.leads > 0, ArticleDay.leads_set == lead_goals.fingerprint(goals))
        .limit(1)) is not None
    measured = db.scalar(select(ArticleDay.day).where(
        ArticleDay.client_id == client_id, ArticleDay.source == "metrika", ArticleDay.day >= first,
        ArticleDay.day <= today, ArticleDay.fetched_at.is_not(None)).limit(1)) is not None
    shown, yandex = 0, conns.get(db, client_id)
    if site is not None and site.webmaster_host_id and yandex is not None and yandex.status == "active":
        shown = db.scalar(select(func.count()).select_from(ArticleResult).where(
            ArticleResult.client_id == client_id, ArticleResult.publication_id.in_(ids),
            ArticleResult.source == article_results.SOURCE_INDEX, ArticleResult.status == "ok",
            ArticleResult.state == "in_search")) or 0
    return {"text": text(days, len(pages), visits=visits, leads=leads, shown=shown, stopped=stopped,
                         measured=measured),
            "days": days,
            "behind": days > BEHIND_AFTER and not stopped and visits == 0 and not leads and shown == 0}
