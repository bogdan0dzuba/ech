"""Слоты и текст сводки (решение 51, разделы «Расписание» и «Что в сводке» docs/TELEGRAM-NOTIFY.md).

Слоты считаются по времени Москвы (zoneinfo). Окно сводки: от конца прошлой сводки этого чата (отправленной,
неизвестной или пустой) до времени слота, не длиннее 8 дней; у новой подписки от момента согласия. Строки берутся
только из данных своего client_id. Текст простой, без разметки, не длиннее 4096 знаков (в единицах UTF-16, как считает
Telegram); длинный список обрезается строкой «и еще N». Персональных данных нет: названия статей, адреса, статусы.
Уходит таблицами (`Alert.rich`, sendRichMessage), а если Telegram их не принял, этим простым текстом: строки те же.
"""
import unicodedata
from datetime import datetime, timedelta
from typing import NamedTuple, Optional, cast
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from echo_api import dzen_setup, strategy_service, tg_format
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
        # версия по файлу: о своей переделке письма клиенту нет; сменился файл в репозитории, письмо придет еще раз
        select(Article.id, content.file_sha().label("content_sha256"), Article.title)
        .where(Article.client_id == client_id, Article.status == "in_review", Article.withdrawn_at.is_(None),
               Article.approved_sha256.is_(None) | (Article.approved_sha256 != Article.content_sha256),
               Article.id.not_in(begun),
               Article.id.not_in(service_publication.automatic_ids(db, client_id, moment)))
        .order_by(Article.created_at, Article.id)).all())


# Таблицы оформленной сводки по порядку: ключ части, заголовок, столбцы
PARTS = (("published", "Вышли статьи", ("№", "Когда", "Статья")),
         ("todo", "Нужно от вас", ("Что", "Что сделать")),
         ("news", "Что нового", ("Что", "Подробности")))


class Item(NamedTuple):
    """Строка простого текста и та же строка таблицей: часть (пусто: в таблице ее нет), ячейки, ссылка на статью."""
    line: str
    part: str = ""
    cells: tuple = ()
    url: str = ""


def items(db: Session, client_id, kinds, window_from: datetime, window_to: datetime) -> list[Item]:
    """Строки сводки клиента. Каждый запрос ограничен client_id: чужих данных здесь быть не может."""
    out: list[Item] = []
    if "published" in kinds:
        rows = db.execute(
            select(Publication.channel, Publication.url, Article.title, Publication.published_at)
            .join(Article, Article.id == Publication.article_id)
            .where(Publication.client_id == client_id, Article.client_id == client_id,
                   Publication.status == "published", Publication.published_at > window_from - PUBLISHED_LAG,
                   Publication.published_at <= window_to - PUBLISHED_LAG)
            .order_by(Publication.published_at, Publication.id)).all()
        for channel, url, title, at in rows:
            place = CHANNEL_LABELS.get(channel, "")
            when = _local(cast(datetime, at))  # у вышедшей публикации время есть: условие выше это требует
            line = "Опубликована%s %s: %s" % (place, when, clean(title))
            link = clean(url, 1000) if url else ""
            out.append(Item(line + (" — " + link if link else ""), "published",
                            (when + (", " + place.strip(" ()") if place else ""), clean(title)), link))
    if "awaiting" in kinds:
        if strategy_service.awaits_approval(db, client_id):
            out.append(Item("Ждет согласования план статей на месяц: кабинет Echo AI, «Статьи», «План месяца»", "todo",
                            ("План статей на месяц", "согласуйте в кабинете: «Статьи», «План месяца»")))
        elif topics := strategy_service.system_plan(db, client_id, window_from - PUBLISHED_LAG,
                                                    window_to - PUBLISHED_LAG):
            out.append(Item("Готов план на месяц, новых статей: %d. Лишние темы можно убрать: кабинет Echo AI, "
                            "«Статьи», «План месяца»" % topics, "news",
                            ("План на месяц готов", "новых статей: %d, лишние темы можно убрать в «Плане месяца»"
                             % topics)))
        titles = [row.title for row in awaiting_articles(db, client_id, window_to)]
        if titles:
            out.append(Item("Ждут согласования: %d %s"
                            % (len(titles), _plural(len(titles), "статья", "статьи", "статей"))))
            out.extend(Item("- " + clean(t), "todo", (clean(t), "согласуйте статью")) for t in titles)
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
                out.append(Item("Адрес блога подтвержден: %s. Статьи будут выходить там" % clean(host), "news",
                                ("Адрес блога подтвержден", "статьи будут выходить на %s" % clean(host))))
        dzen = dzen_setup.news(db, client_id, window_to - PUBLISHED_LAG)
        # один раз, в сводке после события
        if dzen and window_from - PUBLISHED_LAG < dzen[1] <= window_to - PUBLISHED_LAG:
            what, action = dzen_setup.SAY[dzen[0]]
            out.append(Item("%s: %s" % (what, action), "todo", (what, action)))
        providers = list(db.scalars(select(Connection.provider)
                                    .where(Connection.client_id == client_id, Connection.status == "needs_action")
                                    .order_by(Connection.provider)))
        for provider in providers:
            label = PROVIDER_LABELS.get(provider)
            name = "Подключение %s" % (label if label else "«%s»" % clean(provider, 32))
            action = PROVIDER_ACTIONS.get(provider, "войдите заново в кабинете")
            out.append(Item("%s требует действия: %s" % (name, action), "todo", (name, action)))
    return out


def collect(db: Session, client_id, kinds, window_from: datetime, window_to: datetime) -> list[str]:
    """Только строки простого текста."""
    return [item.line for item in items(db, client_id, kinds, window_from, window_to)]


def _links(shown: list[Item]) -> str:
    """Ссылки на вышедшие статьи абзацем под таблицей, по номерам ее строк."""
    links = ['<a href="%s">%s</a>' % (tg_format.esc(x.url), n if len(shown) > 1 else "статью")
             for n, x in enumerate(shown, 1) if x.url.startswith(("https://", "http://"))]
    return "<p>Открыть: %s</p>" % ", ".join(links) if links else ""


def _rich(head: str, shown: list[Item], more: int) -> str:
    out = ["<h3>%s</h3>" % tg_format.esc(head)]
    for key, title, columns in PARTS:
        part = [x for x in shown if x.part == key]
        if not part:
            continue
        rows = [list(x.cells) for x in part]
        if key == "published":
            rows = [[n, *cells] for n, cells in enumerate(rows, 1)]
        out.append("<h4>%s</h4>%s" % (title, tg_format.table(list(columns), rows)))
        if key == "published":
            out.append(_links(part))
    if more:
        out.append("<p>и еще %d</p>" % more)
    out.append("<footer>%s</footer>" % tg_format.esc(FOOTER))
    return "".join(out)


def render(found: list[Item], window_from: datetime, window_to: datetime) -> Optional[tg_format.Alert]:
    """Сводка (простой текст и таблицами) или None, если сказать нечего (пустая сводка не отправляется)."""
    if not found:
        return None
    head = "Echo AI: сводка на %s (МСК)" % _local(window_to)
    out = [head]
    used = tg_len(head) + 1 + tg_len(FOOTER)  # строка отписки есть в каждой сводке
    shown, more = [], 0
    for index, item in enumerate(found):
        rest = len(found) - index
        # запас под строку «и еще N» (до 5 цифр)
        if used + 1 + tg_len(item.line) + (0 if rest == 1 else 1 + len("и еще 99999")) > TEXT_LIMIT:
            out.append("и еще %d" % rest)
            more = rest
            break
        out.append(item.line)
        shown.append(item)
        used += 1 + tg_len(item.line)
    out.append(FOOTER)
    return tg_format.Alert("\n".join(out), _rich(head, shown, more))


def build(db: Session, client_id, kinds, window_from: datetime, window_to: datetime) -> Optional[tg_format.Alert]:
    return render(items(db, client_id, [k for k in kinds if k in KINDS], window_from, window_to),
                  window_from, window_to)
