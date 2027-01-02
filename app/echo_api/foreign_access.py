"""Сайт клиента не открывается из-за границы: подозрение для сотрудника (Issue #2064, экран «Где появиться»).

Хостинг или защита сайта иногда не пускают зарубежные адреса. В robots.txt этого не видно, с нашего сервера сайт
открывается, а ChatGPT и Perplexity прочитать его не могут. Косвенный признак уже собран: PageSpeed открывает главную
с серверов Google, и сборщик помнит дни, когда страница ему не открылась. Открывается ли сайт у нас, раз в сутки
проверяет page_check. Новых запросов к сайту здесь нет. Это
подозрение, а не факт: отдельно робота ChatGPT мы не проверяем и чужим именем сайт не открываем.
"""
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from echo_api import page_check
from echo_api import pagespeed_collect as ps
from echo_api import site_health as sh
from echo_api.models import Site, SiteSpeedRun, now

DAYS = 3  # столько дней замера подряд главная не открылась: разовый сбой сайта сюда не попадает
WINDOW = timedelta(days=30)  # за это время должны набраться DAYS; начало ищем во всех замерах, иначе «с ...» ползло бы
FRESH = timedelta(days=7)  # последний отказ старше: сбор мог остановиться, говорить «сейчас» нельзя


def view(db: Session, client_id) -> dict | None:
    """{since, last, days, opened_on}: с какого дня и сколько дней замера главная не открывается у Google ни с телефона,
    ни с компьютера, и когда сайт после этого открыл наш робот (None: не открывал). Не о чем говорить: None."""
    site = db.scalar(select(Site).where(Site.client_id == client_id))
    home = ps.home_url(site) if site is not None else None
    if site is None or home is None:
        return None
    moment = now()
    run = SiteSpeedRun
    rows = db.execute(select(run.strategy, run.day, run.status, run.error).where(
        run.client_id == client_id, run.url == home)).all()
    opened = max((day for _, day, status, _ in rows if status == "ok"), default=None)
    # день считаем при отказе у обоих устройств: удачный замер неделю не повторяется, и отказы одного телефона при
    # открывшемся компьютере говорят о самой странице, а не о закрытом сайте
    shut = [{day for s, day, _, error in rows if s == device and error == ps.UNREACHABLE} for device in ps.STRATEGIES]
    days = sorted(day for day in set.intersection(*shut) if opened is None or day > opened)
    month, week = ((moment - ago).astimezone(sh.MSK).date() for ago in (WINDOW, FRESH))
    if sum(day >= month for day in days) < DAYS or days[-1] < week:
        return None
    opened_on = None
    ours = page_check.opened(db, client_id, site)
    if ours is not None and (read_on := ours[0].astimezone(sh.MSK).date()) >= days[0]:
        if ours[1] is False:
            return None  # не открылся и у нас: сайт лежит или закрыт для всех, это другая беда
        opened_on = read_on.isoformat() if ours[1] else None
    return {"since": days[0].isoformat(), "last": days[-1].isoformat(), "days": len(days), "opened_on": opened_on}
