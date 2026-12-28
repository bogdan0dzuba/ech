"""Темп публикации на сайт по тарифу клиента (слова владельца 18.12.2026 о действующей коммерческой модели:
«30 статей в месяц. Одна статья в день»; решение 959) и по оферте, п. 2.2: не больше одной статьи в день.

У клиента с действующим потолком статей месяца (`service_package.month_cap` на день по Москве: открытый начавшийся пакет
или исключение с причиной, решения 145 и 827) на сайт выходит одна статья в сутки при любом объеме: из пакета больше 31
статьи остаток выходит в следующие дни. Нет ни пакета, ни исключения: предел клиента `client.site_daily_limit`
(решение 35, 0..2, по умолчанию 2). Внешнему клиенту без оплаченного пакета выпуск закрывает work_access.

При одной статье в сутки счет идет по дням Москвы (`busy_since`): скользящие 24 часа сдвигали каждую следующую статью на
время ее доставки (PR на сайт больше часа), и за месяц выходило меньше статей, чем дней."""
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from echo_api import service_package as sp
from echo_api.models import Client

MSK = ZoneInfo("Europe/Moscow")
ROLLING = timedelta(hours=24)
MIN_GAP = timedelta(hours=20)  # между началом соседних отправок: не вечером и сразу после полуночи
SEND_FROM, SEND_TO = 10, 21  # часы по Москве, когда начинаются отправки статей на сайт и анонсов в каналы
SITE_PER_DAY = 1  # статей в сутки по тарифу: столько обещает оферта, больше не выпускаем и при большом пакете


def pace(db: Session, client_id, on: date) -> int | None:
    """Публикаций на сайт в сутки у клиента с потолком месяца или None, если потолка нет."""
    cap, _ = sp.month_cap(db, client_id, on)
    return None if cap is None else SITE_PER_DAY


def channel_limit(client: Client, site_cap: int) -> int:
    """Действующий предел канала с автоматическими анонсами: не реже сайта, иначе анонсы не успевают за статьями и
    устаревают (решение 1286). 0 останавливает канал."""
    return max(client.channel_daily_limit, site_cap) if client.channel_daily_limit > 0 else 0


def site_limit(db: Session, client: Client, at: datetime | date) -> int:
    """Действующий предел публикаций на сайт за сутки: min(site_daily_limit, темп). Сутки по Москве."""
    on = at.astimezone(MSK).date() if isinstance(at, datetime) else at
    p = pace(db, client.id, on)
    return client.site_daily_limit if p is None else min(client.site_daily_limit, p)


def send_time(now: datetime) -> bool:
    """Новые отправки начинаются днем по Москве: ночной анонс разбудил бы подписчиков. Начатая доставка и сверки идут
    в любое время."""
    return SEND_FROM <= now.astimezone(MSK).hour < SEND_TO


def day_start(now: datetime) -> datetime:
    return datetime.combine(now.astimezone(MSK).date(), time.min, tzinfo=MSK)


def busy_since(now: datetime, limit: int) -> datetime:
    """С какого времени начатые отправки занимают место в суточном пределе. Предел 1: сегодняшние по Москве и все моложе
    MIN_GAP, поэтому сдвиг за сутки не копится. Предел больше: скользящие 24 часа.
    Граница сама место не занимает, поэтому у дня она за миг до полуночи: начатое ровно в 00:00 это сегодня."""
    if limit > 1:
        return now - ROLLING
    return min(day_start(now) - timedelta(microseconds=1), now - MIN_GAP)
