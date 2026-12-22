"""Темп публикации на сайт по тарифу клиента (слова владельца 18.12.2026 о действующей коммерческой модели:
«30 статей в месяц. Одна статья в день»; решение 959).

Предел публикатора на сайт за скользящие сутки берется как меньшее из `client.site_daily_limit` (решение 35, 0..2,
по умолчанию 2) и темпа от действующего потолка статей месяца (`service_package.month_cap` на день по Москве: открытый
начавшийся пакет или исключение с причиной, решения 145 и 827): до 31 статьи в месяц одна в сутки, больше (до 60)
две. Нет ни пакета, ни исключения: прежний предел клиента. Колонки и миграции нет: темп следует из тарифа и
исключения и меняется вместе с ними.
"""
from datetime import date, datetime
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from echo_api import service_package as sp
from echo_api.models import Client

MSK = ZoneInfo("Europe/Moscow")
ONE_A_DAY_UP_TO = 31  # статей в месяц, при которых публикатор выпускает одну статью в сутки


def pace(db: Session, client_id, on: date) -> int | None:
    """Публикаций на сайт в сутки по действующему потолку месяца или None, если потолка нет."""
    cap, _ = sp.month_cap(db, client_id, on)
    if cap is None:
        return None
    return 1 if cap <= ONE_A_DAY_UP_TO else 2


def channel_limit(client: Client, site_cap: int) -> int:
    """Действующий предел канала с автоматическими анонсами: не реже сайта, иначе анонсы не успевают за статьями и
    устаревают (решение 1286). 0 останавливает канал."""
    return max(client.channel_daily_limit, site_cap) if client.channel_daily_limit > 0 else 0


def site_limit(db: Session, client: Client, at: datetime | date) -> int:
    """Действующий предел публикаций на сайт за сутки: min(site_daily_limit, темп). Сутки по Москве."""
    on = at.astimezone(MSK).date() if isinstance(at, datetime) else at
    p = pace(db, client.id, on)
    return client.site_daily_limit if p is None else min(client.site_daily_limit, p)
