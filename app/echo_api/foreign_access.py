"""Сайт клиента не открывается из-за границы: подозрение для сотрудника (Issue #2064, экран «Где появиться»).

Хостинг или защита сайта иногда не пускают зарубежные адреса. В robots.txt этого не видно, с нашего сервера сайт
открывается, а ChatGPT и Perplexity прочитать его не могут. Косвенный признак уже собран: PageSpeed открывает главную
с серверов Google, и сборщик помнит дни, когда страница ему не открылась. Новых запросов к сайту здесь нет. Это
подозрение, а не факт: отдельно робота ChatGPT мы не проверяем и чужим именем сайт не открываем.
"""
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from echo_api import pagespeed_collect as ps
from echo_api import site_health as sh
from echo_api.models import Site, SitePlan, SiteSpeedRun, now

DAYS = 3  # столько дней замера подряд главная не открылась: разовый сбой сайта сюда не попадает
WINDOW = timedelta(days=30)
FRESH = timedelta(days=7)  # последний отказ старше: сбор мог остановиться, говорить «сейчас» нельзя


def view(db: Session, client_id) -> dict | None:
    """{since, last, days, opened_on}: с какого дня и сколько дней замера подряд главная не открывается у Google, и
    когда ее после этого открыл наш робот (None: не проверяли). Не о чем говорить: None."""
    site = db.scalar(select(Site).where(Site.client_id == client_id))
    home = ps.home_url(site) if site is not None else None
    if home is None:
        return None
    moment = now()
    rows = db.execute(select(SiteSpeedRun.day, SiteSpeedRun.status, SiteSpeedRun.error).where(
        SiteSpeedRun.client_id == client_id, SiteSpeedRun.url == home, SiteSpeedRun.fetched_at >= moment - WINDOW)).all()
    opened = max((day for day, status, _ in rows if status == "ok"), default=None)
    days = sorted({day for day, _, error in rows if error == ps.UNREACHABLE and (opened is None or day > opened)})
    if len(days) < DAYS or days[-1] < (moment - FRESH).astimezone(sh.MSK).date():
        return None
    plan = db.get(SitePlan, client_id)
    ours = None
    if plan is not None and plan.site_url == site.url and plan.finished_at is not None and isinstance(plan.result, dict):
        read_on = plan.finished_at.astimezone(sh.MSK).date()
        if read_on >= days[0]:
            if plan.result.get("status") != "ok":
                return None  # не открылся и у нас: сайт лежит или закрыт для всех, это другая беда
            ours = read_on.isoformat()
    return {"since": days[0].isoformat(), "last": days[-1].isoformat(), "days": len(days), "opened_on": ours}
