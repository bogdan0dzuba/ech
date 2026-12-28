"""Слоты и текст сводки (решение 51, разделы «Расписание» и «Что в сводке» docs/TELEGRAM-NOTIFY.md).

Слоты считаются по времени Москвы (zoneinfo). Окно сводки: от конца прошлой сводки этого чата (отправленной,
неизвестной или пустой) до времени слота, не длиннее 8 дней; у новой подписки от момента согласия. Строки берутся
только из данных своего client_id. Текст простой, без разметки, не длиннее 4096 знаков (в единицах UTF-16, как считает
Telegram); длинный список обрезается строкой «и еще N». Персональных данных нет: названия статей, адреса, статусы.
"""
import unicodedata
from datetime import datetime, timedelta
from typing import Optional
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from echo_api import strategy_service
from echo_api.models import Article, ClientBlog, Connection, NotifyMessage, Publication
from echo_api.publishing import content, service_publication
from echo_api.telegram_publisher import _BIDI as BIDI  # символы смены направления текста (U+202E и др.)
from echo_api.telegram_publisher import tg_len

MSK = ZoneInfo("Europe/Moscow")
SLOT_MAX_AGE = timedelta(hours=3)  # слот старше не создается: его содержимое войдет в следующую сводку
MAX_WINDOW = timedelta(days=8)
# Публикатор пишет published_at = время начала шага, а фиксирует строку позже (сверка, сеть). Без запаса статья,
# зафиксированная после создания слота с published_at до слота, не попала бы ни в одну сводку. Поэтому опубликованные
# берутся из окна, сдвинутого на час назад; у каждой строки свое время, заголовок сводки без диапазона.
# Согласование плана системой берется из того же сдвинутого окна: время записи журнала тоже раньше ее фиксации.
PUBLISHED_LAG = timedelta(hours=1)
TEXT_LIMIT = 4096
SLOTS = {  # частота -> часы по Москве
    "daily1": (10,),
    "daily2": (10, 18),
    "daily3": (9, 14, 19),
    "weekly": (10,),  # только понедельник
}
KINDS = ("published", "awaiting", "connections")
FOOTER = "Остановить: /stop в этом чате или кабинет Echo AI, Уведомления"  # отписка в каждой сводке, как в письмах
CHANNEL_LABELS = {"site": "", "tg": " (Telegram)", "max": " (MAX)", "vk": " (ВКонтакте)", "ok": " (Одноклассники)",
                  "dzen": " (Дзен)", "threads": " (Threads)"}
PROVIDER_LABELS = {"yandex": "Яндекса", "google": "Google"}  # Google: Search Console и GA4 (Issue #332)
# что сделать клиенту: Google не способ входа, его подключают заново, а не входят
PROVIDER_ACTIONS = {"google": "подключите Google заново в кабинете"}


def due_slots(frequency: str, moment: datetime) -> list[datetime]:
    """Слоты частоты, которые уже наступили и моложе 3 часов (в UTC, по возрастанию)."""
    hours = SLOTS.get(frequency, ())
    local = moment.astimezone(MSK)
    out = []
    for back in (0, 1):  # вчерашний вечерний слот еще может быть моложе 3 часов
        day = (local - timedelta(days=back)).date()
        if frequency == "weekly" and day.weekday() != 0:
            continue
        for hour in hours:
            slot = datetime(day.year, day.month, day.day, hour, tzinfo=MSK)
            if slot <= moment and moment - slot < SLOT_MAX_AGE:
                out.append(slot.astimezone(moment.tzinfo))
    return sorted(out)


def window_start(db: Session, chat, slot_at: datetime) -> Optional[datetime]:
    """Начало окна сводки или None, если окна нет (согласие дано позже слота)."""
    previous = db.scalar(select(func.max(NotifyMessage.window_to)).where(
        NotifyMessage.chat_id == chat.id, NotifyMessage.status.in_(("sent", "unknown", "skipped"))))
    if chat.consent_at is None:
        return None
    # не раньше согласия: после отвязки и новой привязки старые сводки этого чата не тянут окно назад
    start = chat.consent_at if previous is None else max(previous, chat.consent_at)
    start = max(start, slot_at - MAX_WINDOW)
    return start if start < slot_at else None


def clean(value: object, limit: int = 300) -> str:
    """Одна строка без управляющих знаков и переводов строк (в сводку не должна попасть разметка строк)."""
    text = "".join("" if c in BIDI else " " if unicodedata.category(c) in ("Cc", "Zl", "Zp") else c
                   for c in str(value or ""))
    return " ".join(text.split())[:limit]


def _plural(n: int, one: str, few: str, many: str) -> str:
    if n % 10 == 1 and n % 100 != 11:
        return one
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return few
    return many


def _local(moment: datetime) -> str:
    return moment.astimezone(MSK).strftime("%d.%m %H:%M")


def awaiting_articles(db: Session, client_id, moment: datetime) -> list:
    """Статьи, которые ждут решения клиента: (id, content_sha256, title). Общее правило сводки и письма (#626)."""
    begun = select(Publication.article_id).where(Publication.client_id == client_id,
                                                 Publication.status.in_(content.STARTED))
    return list(db.execute(
        select(Article.id, Article.content_sha256, Article.title)
        .where(Article.client_id == client_id, Article.status == "in_review", Article.withdrawn_at.is_(None),
               Article.approved_sha256.is_(None) | (Article.approved_sha256 != Article.content_sha256),
               Article.id.not_in(begun),
               Article.id.not_in(service_publication.automatic_ids(db, client_id, moment)))
        .order_by(Article.created_at, Article.id)).all())


def collect(db: Session, client_id, kinds, window_from: datetime, window_to: datetime) -> list[str]:
    """Строки сводки клиента. Каждый запрос ограничен client_id: чужих данных здесь быть не может."""
    lines: list[str] = []
    if "published" in kinds:
        rows = db.execute(
            select(Publication.channel, Publication.url, Article.title, Publication.published_at)
            .join(Article, Article.id == Publication.article_id)
            .where(Publication.client_id == client_id, Article.client_id == client_id,
                   Publication.status == "published", Publication.published_at > window_from - PUBLISHED_LAG,
                   Publication.published_at <= window_to - PUBLISHED_LAG)
            .order_by(Publication.published_at, Publication.id)).all()
        for channel, url, title, at in rows:
            line = "Опубликована%s %s: %s" % (CHANNEL_LABELS.get(channel, ""), _local(at), clean(title))
            lines.append(line + (" — " + clean(url, 1000) if url else ""))
    if "awaiting" in kinds:
        if strategy_service.awaits_approval(db, client_id):
            lines.append("Ждет согласования план статей на месяц: кабинет Echo AI, «Статьи», «План месяца»")
        elif topics := strategy_service.system_plan(db, client_id, window_from - PUBLISHED_LAG,
                                                    window_to - PUBLISHED_LAG):
            lines.append("Готов план на месяц, новых статей: %d. Лишние темы можно убрать: кабинет Echo AI, "
                         "«Статьи», «План месяца»" % topics)
        titles = [row.title for row in awaiting_articles(db, client_id, window_to)]
        if titles:
            lines.append("Ждут согласования: %d %s" % (len(titles), _plural(len(titles), "статья", "статьи", "статей")))
            lines.extend("- " + clean(t) for t in titles)
    if "connections" in kinds:
        # запись домена блога проверяется и без кнопки (Issue #499): о готовности узнают из сводки
        # обещаем выход только тогда, когда запись ведет к нам и площадка клиента у публикатора именно блог
        host = db.scalar(select(ClientBlog.host).where(
            ClientBlog.client_id == client_id, ClientBlog.enabled, ClientBlog.dns_status == "ok",
            ClientBlog.verified_at > window_from - PUBLISHED_LAG, ClientBlog.verified_at <= window_to - PUBLISHED_LAG))
        if host:
            from echo_api.publishing.live import site_target

            target = site_target(db, client_id)
            if target["ready"] and target["kind"] == "blog":
                lines.append("Адрес блога подтвержден: %s. Статьи будут выходить там" % clean(host))
        providers = list(db.scalars(select(Connection.provider)
                                    .where(Connection.client_id == client_id, Connection.status == "needs_action")
                                    .order_by(Connection.provider)))
        for provider in providers:
            label = PROVIDER_LABELS.get(provider)
            lines.append("Подключение %s требует действия: %s"
                         % (label if label else "«%s»" % clean(provider, 32),
                            PROVIDER_ACTIONS.get(provider, "войдите заново в кабинете")))
    return lines


def render(lines: list[str], window_from: datetime, window_to: datetime) -> Optional[str]:
    """Текст сводки или None, если сказать нечего (пустая сводка не отправляется)."""
    if not lines:
        return None
    head = "Echo AI: сводка на %s (МСК)" % _local(window_to)
    out = [head]
    used = tg_len(head) + 1 + tg_len(FOOTER)  # строка отписки есть в каждой сводке
    for index, line in enumerate(lines):
        rest = len(lines) - index
        # запас под строку «и еще N» (до 5 цифр)
        if used + 1 + tg_len(line) + (0 if rest == 1 else 1 + len("и еще 99999")) > TEXT_LIMIT:
            out.append("и еще %d" % rest)
            break
        out.append(line)
        used += 1 + tg_len(line)
    out.append(FOOTER)
    return "\n".join(out)


def build(db: Session, client_id, kinds, window_from: datetime, window_to: datetime) -> Optional[str]:
    return render(collect(db, client_id, [k for k in kinds if k in KINDS], window_from, window_to),
                  window_from, window_to)
