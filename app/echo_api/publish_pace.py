"""Темп публикации на сайт по тарифу клиента (слова владельца 18.12.2026 о действующем тарифе: «30 статей в месяц,
одна статья в день»; решение 957).

Предел публикатора на сайт за скользящие сутки берется как меньшее из `client.site_daily_limit` (решение 35, 0..2,
по умолчанию 2) и темпа открытого пакета, который уже начался: до 31 статьи в месяц одна в сутки, больше (до 60 по
справочнику тарифов) две, иначе месяц не успеть. Клиент без пакета работает по-прежнему (`site_daily_limit`). Так
недовыполнение прошлых месяцев тоже выходит по одной в сутки, пачек нет. Колонки и миграции нет: темп следует из
тарифа и меняется вместе с ним.
"""
from datetime import date, datetime
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from echo_api.models import Client, ServicePackage

MSK = ZoneInfo("Europe/Moscow")
ONE_A_DAY_UP_TO = 31  # статей в месяц, при которых хватает одной публикации в сутки


def package_pace(db: Session, client_id, on: date) -> int | None:
    """Публикаций на сайт в сутки по открытому начавшемуся пакету клиента или None, если пакета нет."""
    apm = db.scalar(select(ServicePackage.articles_per_month).where(
        ServicePackage.client_id == client_id, ServicePackage.closed_at.is_(None), ServicePackage.started_on <= on))
    if apm is None:
        return None
    return 1 if apm <= ONE_A_DAY_UP_TO else 2


def site_limit(db: Session, client: Client, at: datetime | date) -> int:
    """Действующий предел публикаций на сайт за сутки: min(site_daily_limit, темп пакета)."""
    on = at.astimezone(MSK).date() if isinstance(at, datetime) else at
    pace = package_pace(db, client.id, on)
    return client.site_daily_limit if pace is None else min(client.site_daily_limit, pace)
