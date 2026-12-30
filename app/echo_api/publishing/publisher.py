"""Публикатор: согласованные статьи и варианты по каналам, без дублей, без пачек (Issue #95, решения 19, 33, 35, 42, 47).

Один запуск (`Publisher.run_once`, таймер раз в 5 минут) делает по порядку:
1. `publishing` без heartbeat дольше 10 минут -> `unknown` (процесс упал во время вызова), оповещение.
2. Сверка `unknown` у площадок с автоматической сверкой (WordPress, блог), не раньше 10 минут после начала попытки.
   found -> published; not_found -> pending, но не больше одного автоповтора на строку (второй раз решает человек);
   ambiguous -> решает человек. ReconcileTooEarly и ReconcileError оставляют unknown без оповещения.
   Площадки без автоматической сверки (Telegram, Тильда, WordPress без права на чужие записи): unknown решает человек
   (экран «Ждет решения» и команда decide, publishing/attention.py поверх `content.resolve_unknown`, решение 150).
3. Захват: под `pg_advisory_xact_lock` клиента в одной транзакции проверяются согласование (approved = content),
   пауза клиента, дата календаря, дневные часы (publish_pace.send_time), суточный предел канала (publish_pace.busy_since: начатые publishing, unknown и
   published; при одной статье в сутки еще и вышедшая сегодня), для варианта канала еще вышедшая статья на сайте; затем условный UPDATE
   `pending -> publishing` с attempt_id, временем, heartbeat и хешем того, что уходит. Вызов площадки после commit.
4. Итог пишется только своей попытке (attempt_id): Published -> published; NotSent -> pending с паузой (3 попытки
   всего, затем failed); Rejected -> failed; Unknown и любое неожиданное исключение -> unknown.
5. Оповещение человеку при каждом переходе в unknown и failed: флаг alert_pending в строке снимается только после
   успешной отправки (сбой оповещения состояние публикации не меняет и не теряется).
0а. Выбор клиентов (A-SCALE-01, решение 89): одной выборкой с пределом берутся только клиенты, у которых сейчас есть что
   делать (согласованная статья наступила и клиент не на паузе; unknown к сверке; строка сверки окна после
   восстановления). Адаптеры открываются только для каналов с такой работой. Обход по кругу по курсору в базе
   (publisher_guard.client_cursor): несколько клиентов с нерасходуемой работой (предел суток) не задерживают остальных.
   Захват (шаг 3) по-прежнему перепроверяет все условия под блокировкой клиента: выборка только подсказка.
   У запуска свой срок RUN_BUDGET (A7-03, Issue #634): после него новые обращения к площадкам не начинаются, начатое
   доводится до итога, следующий запуск продолжает круг с места остановки.
0. Перед всем: опознание базы (restore_guard.py, Issue #373, решение 86). База восстановлена из копии или перенесена:
   запрет отправки до решения человека, очередь помечается на сверку окна от копии до сбоя (restore_check); такие строки
   сверяются по ключу маркера (шаг 2а) и не захватываются до итога сверки.
2б. Канал «репозиторий сайта» (решение 131, docs/SITE-REPO.md, раздел 5): итог `Published` с `remote_status="awaiting"`
   (PR открыт или слит, страницы еще нет) переводит строку в `awaiting`, а не в `published`, во всех четырех местах
   (итог попытки, сверка unknown, сверка перед ручным повтором, сверка окна после восстановления). Адаптер с методом
   `follow` `published` не получает ни на каком пути, кроме итога живой проверки шага «проверка ожидающих»
   (`follow_client`): он идет для строк `awaiting` с наступившим сроком, и при паузе, и при запрете после
   восстановления (только чтение GitHub и сайта), и без доступа (тогда проверяется только адрес).
2в. Блог на поддомене (Issue #620, A12-02, решение 1229): итог публикации тоже `awaiting` (строка в выгрузке блога,
   страницы еще нет). «Вышла» ставит только живая проверка адреса статьи на поддомене (`_follow_blog`: ответ 200, заголовок
   и первый абзац статьи); через 48 часов без страницы одно оповещение и needs_human, строка ждет дальше и остается в
   выгрузке (сама в failed не уходит: страница может выйти после починки доставки).
Публикатор нейросеть не вызывает и опубликованное не меняет и не удаляет.
"""
import re
import sys
import threading
import time
import uuid
from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from urllib.parse import urlsplit

from sqlalchemy import and_, case, distinct, func, literal_column, not_, or_, select, text, update
from sqlalchemy.orm import Session, aliased

from echo_api import (
    alert_sites,
    page_watch_gate,
    publish_pace,
    service_hold,
    service_topics,
    site_baseline,
    site_probe,
    tg_format,
    work_access,
)
from echo_api.models import (
    Article,
    ArticleMedia,
    ArticleVariant,
    Client,
    ClientBlog,
    DraftPicture,
    Publication,
    PublisherGuard,
    RepoBlobApproval,
    Site,
)

from . import (
    crosspost,
    live_page,
    media,
    own_links,
    page_call,
    pictures,
    post_calls,
    prices,
    restore_guard,
    service_publication,
)
from .base import (
    AMBIGUOUS,
    FOUND,
    NOT_FOUND,
    RECONCILE_MIN_DELAY,
    Image,
    NotSent,
    NotSentFree,
    Outgoing,
    PublishError,
    ReconcileError,
    ReconcileTooEarly,
    Rejected,
    Unknown,
    UnknownNeedsHuman,
    fit_target,
)
from .channels import blog_target
from .content import (
    DEAD_LINK,
    DEAD_LINK_STOP,
    MERGE_STOPPED,
    MERGE_TRIES,
    audit,
    lock_client,
    sha256_bytes,
    site_started,
    withdraw_article,
)
from .github_repo import AWAITING, PR_CLOSED, PR_MERGED
from .marker import TOKEN_LEN, VariantError, article_link, post_sha, render_variant, sha256_text
from .mdrender import render_markdown
from .repo_format import too_heavy

STALE_AFTER = timedelta(minutes=10)
_WAITS_SINCE = re.compile(DEAD_LINK + r": с (\d{4}-\d\d-\d\d) ")
_MEDIA_STEM = re.compile(r"([A-Za-z0-9._-]+)\.media/")  # каталог картинок статьи в ссылках markdown (importer)
RECONCILE_DELAY = timedelta(seconds=RECONCILE_MIN_DELAY)
RECONCILE_BACKOFF = timedelta(minutes=30)
PAGE_RETRY = timedelta(hours=1)
MAX_PAGE_CHECKS = 24  # проверок страницы статьи раз в час днем (publish_pace.send_time) до failed с оповещением
# ссылка статьи на страницу своего сайта, которой нет (решение 1951): статья ждет, пока страница откроется
LINK_RETRY = timedelta(hours=3)
LINK_MAX = timedelta(days=7)  # ждет дольше: failed, решает человек
MAX_ATTEMPTS = 3          # попыток всего на строку до failed (первая и два повтора после NotSent)
MAX_AUTO_FROM_UNKNOWN = 1  # автоповторов после сверки not_found на строку; дальше решает человек
# в пределе считаются попытки за сутки, после которых пост вышел или мог выйти: failed тоже, если строка была в unknown
# (человек мог решить «ошибка», а пост вышел); NotSent и явный отказ площадки предел не тратят
COUNTED = ("publishing", "unknown", "published", "awaiting")  # плюс pending и failed с maybe_posted (см. _used)
ALERT_LOCK = (96, 1)  # pg_try_advisory_lock на рассылку оповещений: два запуска не шлют одно и то же (приемка PR 420, С1)
RUN_LOCK = (96, 0)  # pg_try_advisory_lock на время запуска: один публикатор за раз (класс 96, не 95 у клиентов)
HEARTBEAT_EVERY = 30.0  # секунд реального времени между отметками живости во время вызова площадки
HEARTBEAT_MAX = 300.0  # дольше отметку не обновляем: зависший вызов станет unknown с оповещением (попытка до 3 минут)
MAX_CLIENTS_PER_RUN = 100  # клиентов с работой за один запуск; остальных берет следующий запуск по курсору (A-SCALE-01)
# Секунд от старта службы, после которых запуск новых обращений к площадкам не начинает (начатое доводит до итога).
# С задержкой таймера до 30 секунд это меньше его шага в 5 минут: следующий запуск не пропадает. До предела службы
# (TimeoutStartSec 10 минут, дальше systemd обрывает вызов посреди работы) остается время на последний вызов и оповещения
RUN_BUDGET = 240.0
ALERTS_UNTIL = 500.0  # секунд от старта: дальше новых оповещений нет, флаг строки ждет следующего запуска
RUN_LEAST = 60.0  # но не меньше стольких секунд на площадки, даже если срок съела работа до них
MAX_ALERTS_PER_RUN = 20  # отправок оповещений за один запуск (остальные в следующем запуске)
MAX_ALERT_FAILS_IN_ROW = 3  # неудач подряд: дальше за этот запуск не пробуем (Telegram недоступен)
MAX_RECONCILE_ERRORS = 6  # сбоев сверки перед повтором подряд (раз в 30 минут) до failed с оповещением
# проверка ожидающих (awaiting, решение 131): PR открыт, затем слит и ждем выкладку сайта
FOLLOW_OPEN = timedelta(minutes=30)
PR_OPEN_ALERT = timedelta(days=7)  # открыт дольше: одно оповещение и needs_human, строка ждет дальше
PR_OPEN_MAX = timedelta(days=14)  # открыт дольше: failed с оповещением
LIVE_FAST, LIVE_FAST_FOR = timedelta(minutes=15), timedelta(hours=2)
LIVE_SLOW = timedelta(hours=1)
LIVE_ALERT = timedelta(hours=48)  # слит, страницы нет: «возможно, сборка сайта упала», needs_human, проверки раз в 6 часов
LIVE_RARE = timedelta(hours=6)
LIVE_MAX = timedelta(days=7)  # слит или без доступа, страницы нет 7 суток: failed
# Тильда (Issue #807): запись в потоке уже есть, страница должна открыться сразу; дольше значит черновик в потоке или
# другой текст на странице. Проверки раз в 15 минут первые 2 часа, потом раз в час; 6 часов: человеку; 48 часов: failed
TILDA_PAGE_ALERT = timedelta(hours=6)
TILDA_PAGE_MAX = timedelta(hours=48)
TILDA_PREFIX = "tilda:"
# автослияние по согласию клиента (Issue #755): не раньше AUTO_MERGE_AFTER от начала попытки (окно, чтобы владелец сайта
# успел посмотреть или закрыть). PR открывается в той же попытке, а она идет не дольше 3 минут (контракт адаптера), поэтому
# запас 5 минут: от открытия PR проходит не меньше часа, как обещано клиенту. Не больше MERGE_TRIES отказов на раунд
# Окно отсчитывается и от включения согласия: PR, открытые до включения, тоже ждут час после него
AUTO_MERGE_AFTER = timedelta(hours=1, minutes=5)
AUTO_MERGE_REASONS = ("auto_merge_wait", "auto_merge_refused", "auto_merge_edited", "auto_merge_protected",
                      "auto_merge_stopped", "auto_merge_failed")
INDEX_HOLD = page_watch_gate.HOLD_REASON  # решение 1344: PR ждет доли страниц в индексе
PRICE_CHANGED, PRICE_PR = "price_changed", "price_changed_pr"  # Issue #388: в брифе уже другие цены
OPEN_REASONS = ("awaiting_merge", "pr_open_7d", "restore_awaiting", INDEX_HOLD, PRICE_PR) + AUTO_MERGE_REASONS
AWAITING_ALERTS = {
    PRICE_CHANGED: "в брифе сменились цены, а в тексте прежние: не вышло, нужна новая версия текста",
    PRICE_PR: "в брифе сменились цены, а в PR статьи прежние: сами не сольем, попросите владельца сайта закрыть PR",
    "pr_open_7d": "PR со статьей открыт 7 суток, владелец сайта его не слил",
    "pr_open_14d": "PR со статьей не слит 14 суток: публикация остановлена, PR стоит закрыть",
    "pr_closed_unmerged": "владелец сайта закрыл PR без слияния; новый PR только по решению человека",
    "pr_files_foreign": "в слитом PR кроме статьи есть другие файлы; проверьте, что слито",
    "pr_files_foreign_7d": "в слитом PR кроме статьи другие файлы, за 7 суток никто не решил: строка остановлена",
    "merged_not_live_48h": "PR слит 48 часов назад, страницы нет: возможно, сборка сайта упала",
    "merged_not_live_7d": "PR слит 7 суток назад, страницы так и нет",
    "merged_held_48h": "PR статьи слит с правкой владельца сайта, выкладка блога держит этот файл 48 часов: решите "
                       "в «Ждет решения» (файлы блога)",
    "merged_held_rejected": "правку владельца сайта в слитом PR статьи не выпустили: на сайте статьи нет, решите судьбу "
                            "публикации",
    # оповещение, не отправленное до слияния или до выпуска файла в «Ждет решения» (решение 1013), уходит уже с этой
    # причиной (Ж1 приемки «сломай» PR 1013): текст не должен говорить «ждет слияния»
    "merged_waiting_live": "PR статьи уже слит, ждем страницу после выкладки сайта",
    "owner_edited": "статья вышла с правками владельца сайта (не согласованная версия)",
    "awaiting_no_access_7d": "доступа к репозиторию нет, страница за 7 суток не появилась",
    "tilda_page_not_live_6h": "запись в потоке Тильды есть, а страница на сайте за 6 часов не открылась или показывает "
                              "другой текст: проверьте поток (черновик, скрытая запись) и страницу",
    "tilda_page_not_live_48h": "запись в потоке Тильды есть, страница на сайте за 48 часов так и не подтвердилась: "
                               "решите вручную, вышла ли статья",
    "restore_awaiting": "база восстановлена из копии, сверка нашла PR статьи; проверьте, что он один",
    "auto_merge_failed": "GitHub %d раза отказал в автослиянии PR статьи (правила ветки, проверки, конфликт или права): "
                         "слейте вручную или разберитесь с правилами" % MERGE_TRIES,
    # оповещение blog_target_gone не ушло, а блог вернули: причина уже «ждем страницу», не «ждет слияния PR» (Issue #1314)
    "blog_export": "статья передана в блог, ждем открытия страницы",
    "blog_page_mismatch": "статья передана в блог, страница открывается, но заголовок или текст начала статьи пока не совпадают",
    # вышла раньше, чем ушло прежнее оповещение: это не «сбой unknown» (самопроверка к Issue #1314)
    "blog_live": "страница статьи в блоге открылась, статья вышла",
    "version_unchecked": "страница статьи открылась, статья вышла; версию файла без доступа к репозиторию не сверить",
    "blog_not_live_48h": "статья передана в блог 48 часов назад, страницы на поддомене нет: проверьте доставку блогов",
    "blog_mismatch_48h": "статья передана в блог 48 часов назад, страница открывается, но заголовок или начало текста не "
                         "совпали с нашей статьей: проверьте страницу",
    DEAD_LINK: "статья ссылается на страницу сайта, которой нет: сама выйдет, когда страница откроется, или исправьте "
               "ссылку в тексте",
    DEAD_LINK_STOP: "статья 7 суток ждала страницу сайта, на которую ссылается: исправьте ссылку в тексте или верните "
                    "страницу и повторите",
    "blog_target_gone": "статья ждала страницы в блоге, но блог выключен, не подтвержден или сменил имя: решите судьбу статьи",
}  # строки awaiting с открытым PR (предел одновременно открытых)
BLOG_LATE = ("blog_not_live_48h", "blog_mismatch_48h")  # страница блога не подтверждена за 48 часов


def _same_alert(reason):
    """Строка все еще о той же причине, о которой ушло оповещение. Две причины «страница блога не подтверждена за 48
    часов» это одно оповещение: параллельный проход мог сменить одну на другую во время отправки (Issue #1244)."""
    return Publication.last_reason.in_(BLOG_LATE) if reason in BLOG_LATE else Publication.last_reason == reason


def utcnow() -> datetime:
    return datetime.now(UTC)


def stderr_notifier(message: str) -> bool:
    """Только журнал службы. Это не доставка: возвращает False, флаг оповещения остается, число доставок не растет
    (A-INT-01, решение 95). Для боевого запуска служит `telegram_notifier`."""
    print("ALERT " + message, file=sys.stderr, flush=True)
    return False


def telegram_notifier(message: str) -> bool:
    """Оповещение нам в Telegram (alerts.send). True только если Telegram принял сообщение; нет токена, чата, сбой сети,
    отказ Telegram: False. Текст проходит redact (токены и ключи в Telegram не уходят)."""
    from echo_api import alerts
    from echo_api.telegram_publisher import redact

    if isinstance(message, tg_format.Alert):  # redact вернул бы обычную строку: таблица и ссылка пропали бы
        return alerts.send(tg_format.Alert(redact(message), redact(message.rich), message.button)) is True
    return alerts.send(redact(message)) is True


def publication_alert(client_id, site: str, article_slug: str, channel: str, what: str, *more: tuple):
    """Оповещение о статье клиента: сайт, таблица и ссылка в его карточку (alert_sites)."""
    rows = [("Статья", article_slug), ("Канал", channel), ("Что случилось", what), *more]
    return alert_sites.compose("Публикация статьи", ("Что", "Сейчас"), [alert_sites.Card(client_id, site, rows)],
                               line=lambda row: "- %s: %s." % row)


HOLD_REASONS = {  # restore_guard.REASONS словами; те же причины экран называет сам (web/src/admin/holdModel.ts)
    "run_gap": "публикатор не запускался больше часа или сбились часы сервера (простой или откат)",
    "db_identity_changed": "базу восстановили из копии или перенесли",
    "guard_missing": "в базе нет записи о публикаторе",
    "manual": "включил сотрудник",
}


def hold_alert(reason: str, window_from: datetime | None) -> tg_format.Alert:
    """Запрет отправки (restore_guard): причина, что стоит и кнопка на экран, где его снимают (Issue #2126)."""
    since = window_from.astimezone(publish_pace.MSK).strftime("%d.%m.%Y %H:%M МСК") if window_from else "нет данных"
    rows = [("Причина", HOLD_REASONS.get(reason, reason)),
            ("Стоят", "статьи, отчеты и письма клиентам, настройка и правка сайтов"),
            ("Проверить посты", "с " + since if window_from else since),
            ("Снять", "«Настройки», «Состояние движка», только суперадмин")]
    return tg_format.card("Отправка запрещена. %s." % "; ".join("%s: %s" % row for row in rows), "Отправка запрещена", rows,
                          ("Проверить и снять", "/admin/engine"))


def raise_alert(attempt_id=None, *, now: datetime) -> dict:
    """Значения UPDATE для строки, у которой возникло событие оповещения (unknown, failed, итог сверки).
    Новое событие (флаг был снят) пишет попытку, время и счетчик с нуля. Событие, которое еще не подтверждено, сохраняет
    возраст и счетчик: возраст считается от первого неподтвержденного. attempt_id: попытка события; без нее берется
    попытка строки до этого UPDATE (у строки, сброшенной в pending, она уже обнулена)."""
    was = Publication.alert_pending.is_(True)
    return dict(
        alert_pending=True,
        alert_since=case((was, func.coalesce(Publication.alert_since, now)), else_=now),
        alert_tries=case((was, Publication.alert_tries), else_=0),
        # попытка первого неподтвержденного события, как и его возраст и счетчик (приемка PR 420, С4)
        alert_attempt_id=case((was, func.coalesce(Publication.alert_attempt_id, attempt_id)), else_=attempt_id)
        if attempt_id is not None else case((was, Publication.alert_attempt_id), else_=Publication.attempt_id),
    )


@dataclass(frozen=True)
class Claimed:  # prev_*: значения строки до захвата, их возвращает отмена захвата (_way_changed)
    publication_id: uuid.UUID
    client_id: uuid.UUID
    attempt_id: uuid.UUID
    attempt_started_at: datetime
    attempts: int
    page_checks: int
    channel: str
    item: Outgoing
    sha256: str
    reconcile_first: bool = False
    prev_attempt_started_at: datetime | None = None
    prev_attempt_sha256: str | None = None
    prev_reconcile_after: datetime | None = None
    reconcile_errors: int = 0
    service_authorized: bool = False
    prev_target: str | None = None


class _WayChanged(Exception):
    """Клиент сменил способ публикации, пока статья была в работе: записывать итог нельзя (решение 1429)."""


@dataclass
class RunReport:
    counts: Counter = field(default_factory=Counter)

    def add(self, name: str, n: int = 1) -> None:
        self.counts[name] += n


def _reason(exc: BaseException) -> str:
    """Текст только у ошибок площадки (адаптеры обещают в них ни паролей, ни текста статьи); у неожиданных только тип."""
    if not isinstance(exc, PublishError):
        return type(exc).__name__[:300]
    msg = str(exc).replace("\n", " ").strip()
    return ("%s: %s" % (type(exc).__name__, msg) if msg else type(exc).__name__)[:300]


def _awaiting(post) -> bool:
    return getattr(post, "remote_status", "") == AWAITING


def _blog_row(pub) -> bool:
    """Строка блога на поддомене (назначение `blog:хост`, решение 120): «вышла» дает только живая проверка адреса."""
    return (pub.target or "").startswith("blog:")


def _by_page(adapter) -> bool:
    """Блог на поддомене: внешних записей нет, сверка всегда отвечает «не найдено» (channels.BlogChannel)."""
    return bool(getattr(adapter, "confirms_by_page", False))


def _follows(adapter) -> bool:
    """Адаптер канала с ожиданием внешнего слияния (решение 131): «вышло» ставит только проверка ожидающих."""
    return adapter is not None and callable(getattr(adapter, "follow", None))


def _run_lock_held(conn) -> bool:
    """Блокировка запуска (pg_try_advisory_lock) еще принадлежит этому соединению. Сбой проверки: считаем, что потеряна."""
    try:
        return bool(conn.execute(text(
            "SELECT EXISTS (SELECT 1 FROM pg_locks WHERE locktype = 'advisory' AND classid = :a AND objid = :b "
            "AND objsubid = 2 AND pid = pg_backend_pid() AND granted)"), {"a": RUN_LOCK[0], "b": RUN_LOCK[1]}).scalar())
    except Exception:
        return False


class Publisher:
    def __init__(self, sessions, source, notifier=stderr_notifier, *, secret: bytes, clock=utcnow, page_ok=None,
                 max_claims_per_client: int = 10, single_run: bool = True, heartbeat_every: float = HEARTBEAT_EVERY,
                 max_clients_per_run: int = MAX_CLIENTS_PER_RUN, live_check=None, dead_link=None,
                 run_gap: timedelta | None = restore_guard.RUN_GAP, run_budget: float | None = RUN_BUDGET,
                 started: float | None = None, monotonic=time.monotonic):
        """sessions: фабрика Session; source.get(db, client_id, channel) -> ChannelAdapter | None;
        page_ok(url) -> bool: страница статьи отвечает 200 (раздел 14.6) до публикации варианта в канал;
        без проверки варианты каналов не публикуются. run_gap: разрыв между запусками, включающий запрет (Issue #622);
        None только в тестах, где поддельные часы перескакивают часы между запусками, а таймер «не шел».
        run_budget: срок запуска в секундах от started (показание monotonic на старте службы; None: от run_once)."""
        if not isinstance(secret, bytes) or len(secret) < 32:
            raise ValueError("ECHO_MARKER_SECRET: не короче 32 байт")
        self._sessions = sessions
        self._source = source
        self._notify = notifier
        self._secret = secret
        self._clock = clock
        self._page_ok = page_ok
        self._live = live_check or live_page.check  # (url, title, fragment) -> ok | not_found | not_ready | mismatch
        self._live_injected = live_check is not None  # тесты: подмена проверки и для блога
        self._dead_link = dead_link or own_links.first_dead  # ([адреса], fetcher_factory, [прежние]) -> адрес, которого нет, или ""
        self._max_claims = max_claims_per_client
        self._single_run = single_run
        self._heartbeat_every = heartbeat_every
        if max_clients_per_run < 1:
            raise ValueError("max_clients_per_run: не меньше 1")
        self._max_clients = max_clients_per_run
        self._run_gap = run_gap
        self._run_budget = run_budget
        self._started = started
        self._monotonic = monotonic
        self._deadline: float | None = None  # ставится в run_once, вместе с _alerts_until
        self._alerts_until: float | None = None
        self._late = False
        self._lock_lost = False
        self._lock_held = None  # проверка «блокировка запуска еще за нами», ставится в run_once

    # ---------- запуск ----------
    def run_once(self) -> RunReport:
        """Один запуск. Второй одновременный запуск выходит сразу (блокировка сессии PostgreSQL)."""
        report = RunReport()
        self._lock_lost = self._late = False
        if self._run_budget is not None:
            now = self._monotonic()
            started = now if self._started is None else self._started
            self._deadline = max(started + self._run_budget, now + min(RUN_LEAST, self._run_budget))
            self._alerts_until = started + ALERTS_UNTIL
        if not self._single_run:
            return self._run(report)
        with self._sessions() as lock_db:
            # отдельное соединение в autocommit: блокировка сессии живет, пока оно открыто (упал процесс: снята)
            conn = lock_db.connection(execution_options={"isolation_level": "AUTOCOMMIT"})
            args = {"a": RUN_LOCK[0], "b": RUN_LOCK[1]}
            if not conn.execute(text("SELECT pg_try_advisory_lock(:a, :b)"), args).scalar():
                # другой запуск идет: только зависшие и оповещения (без сверки и захвата, иначе дубль); если тот
                # запуск завис на вызове, его строка без отметки живости станет unknown и человек узнает
                report.add("busy")
                self.recover_stale(report)
                self.send_alerts(report)
                return report
            self._lock_held = lambda: _run_lock_held(conn)
            try:
                return self._run(report)
            finally:
                self._lock_held = None
                try:
                    conn.execute(text("SELECT pg_advisory_unlock(:a, :b)"), args)
                except Exception as e:  # соединение оборвалось: блокировка снята вместе с ним, исходную ошибку не прячем
                    print("run lock unlock: %s" % type(e).__name__, file=sys.stderr, flush=True)

    def _run(self, report: RunReport) -> RunReport:
        held = self.guard_check(report)
        self.recover_stale(report)
        if not held:
            self.prepare_announcements(report)
        work, after = self._clients_with_work(held, report)
        done = None  # последний клиент, с которым закончили
        for n, (client_id, channels) in enumerate(work):
            if not self._may_go_on(report):  # блокировка потеряна или срок вышел: оповещения ниже все равно уходят
                break
            self._save_cursor(client_id, report)  # до обработки: клиент, на котором запуск упал, не может остановить круг
            self._serve(client_id, channels, held, report)
            if self._late:  # срок вышел посреди клиента: в следующем запуске он первый, со всем сроком
                if done is not None:
                    self._save_cursor(done, report)
                break
            done = client_id
        else:
            n = len(work)
            if work:
                self._save_cursor(after, report)
        if self._late:
            report.add("clients_left", len(work) - n)
        self.settle_manual(report)
        self.send_alerts(report)
        return report

    def _serve(self, client_id, channels, held: bool, report: RunReport) -> None:
        """Вся работа одного клиента за этот запуск."""
        adapters = {}
        try:
            adapters = self._adapters(client_id, channels, report)
            missing = [ch for ch in channels if ch not in adapters]
            if missing and self._may_go_on(report):
                self.restored_without_adapter(client_id, missing, report)
            if self._may_go_on(report):  # строки awaiting проверяются и без доступа (только адрес) и при запрете
                self.follow_client(client_id, adapters, report)
            if adapters and self._may_go_on(report):
                self.reconcile_restored(client_id, adapters, report)
                self.reconcile_client(client_id, adapters, report)
                if held:  # запрет после восстановления: только сверка, ни одной отправки
                    return
                for _ in range(self._max_claims):
                    if not self._may_go_on(report):
                        break
                    ready = {ch: a for ch, a in adapters.items() if not a.ready()}  # флаг мог встать в запуске
                    claimed = self.claim(client_id, ready, report) if ready else None
                    if claimed is None:
                        break
                    self.publish_claimed(claimed, ready[claimed.channel], report)
        except Exception as e:  # сбой одного клиента не останавливает остальных и оповещения
            # в журнал службы, не в Telegram: иначе сломанное подключение слало бы сообщение каждые 5 минут
            report.add("client_error:" + type(e).__name__)
            print("client %s: %s" % (client_id, type(e).__name__), file=sys.stderr, flush=True)
        finally:
            self._close_all(adapters)

    def _may_go_on(self, report: RunReport) -> bool:
        """Можно начинать следующее обращение к площадке: блокировка запуска наша и срок запуска не вышел (A7-03)."""
        if not self._lock_ok(report):
            return False
        if self._deadline is None or self._monotonic() < self._deadline:
            return True
        if not self._late:
            self._late = True
            report.add("run_deadline")
        return False

    def _save_cursor(self, client_id, report: RunReport) -> None:
        """Следующий запуск начнет с клиента после этого; None: с начала круга."""
        try:
            with self._sessions() as db, db.begin():
                db.execute(update(PublisherGuard).where(
                    PublisherGuard.id == 1, PublisherGuard.client_cursor.is_distinct_from(client_id))
                    .values(client_cursor=client_id))
        except Exception as e:  # noqa: BLE001 - место в круге не повод терять работу запуска и оповещения
            report.add("cursor_error:" + type(e).__name__)

    def _lock_ok(self, report: RunReport) -> bool:
        """Блокировка запуска еще за нами. Нет (соединение оборвалось, ее мог взять второй запуск): запросов на площадки
        этот запуск больше не делает ни для сверки, ни для публикации; счетчик run_lock_lost растет один раз за запуск."""
        if self._lock_held is None or self._lock_held():
            return True
        if not self._lock_lost:
            self._lock_lost = True
            report.add("run_lock_lost")
        return False

    @staticmethod
    def _close_all(adapters) -> None:
        for adapter in adapters.values():
            try:
                adapter.close()
            except Exception:  # закрытие не должно терять итог
                pass

    def _work_filter(self, now: datetime, held: bool):
        """Условие «у строки сейчас есть работа публикатору» (подсказка для выбора клиентов; захват перепроверяет сам).
        Три вида работы: сверка unknown (не ждет человека, срок пришел; идет и при паузе клиента), сверка окна после
        восстановления (restore_check; то же), захват согласованной наступившей статьи (клиент не на паузе, запрета нет)."""
        due = or_(Publication.reconcile_after.is_(None), Publication.reconcile_after <= now)
        reconcile = and_(Publication.status == "unknown", Publication.needs_human.is_(False), due)
        restored = and_(Publication.status == "pending", Publication.restore_check.is_(True), due)
        follow = and_(Publication.status == "awaiting", due)  # проверка ожидающих (решение 131): и при паузе, и при запрете
        if held or not publish_pace.send_time(now):  # запрет после восстановления или ночь: новых отправок нет
            return or_(reconcile, restored, follow)
        site_pub = aliased(Publication)  # строка сайта той же статьи: вариант канала ждет ее выхода (шаг 3, _build)
        variant_ready = and_(
            ArticleVariant.approved_sha256.is_not(None), ArticleVariant.approved_sha256 == ArticleVariant.content_sha256,
            select(site_pub.id).where(site_pub.article_id == Publication.article_id, site_pub.channel == "site",
                                      site_pub.status.in_(("pending", "publishing", "published"))).exists())
        claimable = and_(
            Publication.status == "pending", Publication.restore_check.is_(False), Client.publishing_paused_at.is_(None),
            service_hold.not_held(Client.id, service_hold.LIGHT, now),  # остановка по заявке и статусу, не пауза (#627)
            or_(Publication.not_before.is_(None), Publication.not_before <= now),
            or_(and_(Article.status == "approved", Article.approved_sha256 == Article.content_sha256),
                and_(Publication.channel == "site", Article.status == "in_review", Article.source == "import",
                     service_publication.candidate(now))),
            Article.withdrawn_at.is_(None), or_(Article.publish_after.is_(None), Article.publish_after <= now),
            # анонс без согласования варианта или без разрешения клиента на канал работой не считается
            or_(and_(Publication.channel == "site", ~crosspost.rewriting(Publication.article_id, "site", now)),
                and_(variant_ready, crosspost.may_send(now))),
            # запрет новых статей, пока мало страниц в индексе Google (решение 1344): анонсы вышедших идут
            or_(Publication.channel != "site", not_(page_watch_gate.blocking(Client.id, now))))
        return or_(reconcile, restored, follow, claimable)

    def _clients_with_work(self, held: bool, report: RunReport):
        """Не больше max_clients_per_run клиентов с работой и каналы этой работы, по кругу по client_id; вторым значением
        курсор, который ставится, когда обойдены все выбранные (None: круг пройден).

        Короткие выборки (курсор и сама работа, не больше трех) независимо от числа клиентов в базе; клиент без готовой работы
        (в том числе с pending у несогласованной статьи) в выборку не попадает и адаптер для него не открывается."""
        now = self._clock()
        with self._sessions() as db, db.begin():
            # у скольких клиентов согласованная статья стоит по запрету решения 1344: тем же запросом, что и курсор
            stands = (select(func.count(distinct(Publication.client_id)))
                      .join(Article, Article.id == Publication.article_id)
                      .where(Publication.status == "pending", Publication.mode == "auto",
                             Publication.channel == "site", Article.status == "approved",
                             Article.withdrawn_at.is_(None),
                             or_(Article.publish_after.is_(None), Article.publish_after <= now),
                             page_watch_gate.blocking(Publication.client_id, now)).scalar_subquery())
            cursor, waiting = db.execute(select(PublisherGuard.client_cursor, stands)
                                         .where(PublisherGuard.id == 1)).one_or_none() or (None, 0)
            q = (select(Publication.client_id, func.array_agg(distinct(Publication.channel)))
                 .join(Article, Article.id == Publication.article_id)
                 .join(Client, Client.id == Publication.client_id)
                 .outerjoin(ArticleVariant, ArticleVariant.id == Publication.variant_id)
                 .where(Publication.status.in_(("pending", "unknown", "awaiting")), Publication.mode == "auto",
                        self._work_filter(now, held))
                 .group_by(Publication.client_id).order_by(Publication.client_id).limit(self._max_clients))
            if cursor is None:
                rows = db.execute(q).all()
            else:  # после курсора, а если до конца круга не хватило до предела, с начала круга до курсора
                rows = db.execute(q.where(Publication.client_id > cursor)).all()
                if len(rows) < self._max_clients:
                    rows += db.execute(q.where(Publication.client_id <= cursor)
                                       .limit(self._max_clients - len(rows))).all()
            if len(rows) < self._max_clients:  # все, у кого есть работа, взяты: следующий запуск начнет сначала
                nxt = None
            else:
                nxt = rows[-1][0]
                report.add("clients_batch_full")
            if waiting:  # их статьи стоят по запрету (решение 1344), в выборку они не попали
                report.add("clients_index_share_hold", waiting)
        report.add("clients_selected", len(rows))
        return [(cid, tuple(sorted(chs))) for cid, chs in rows], nxt

    def _adapters(self, client_id, channels, report) -> dict:
        adapters = {}
        try:
            with self._sessions() as db:
                for channel in channels:
                    adapter = self._source.get(db, client_id, channel)
                    if adapter is None:
                        report.add("no_adapter")
                        continue
                    adapters[channel] = adapter
                    not_ready = adapter.ready()
                    if not_ready:
                        report.add("not_ready:" + not_ready[:40])
                        adapters.pop(channel).close()
            return adapters
        except Exception:
            self._close_all(adapters)
            raise

    # ---------- 0. опознание базы ----------
    def guard_check(self, report: RunReport) -> bool:
        """True: действует запрет отправки после восстановления (включен сейчас или раньше и не снят человеком)."""
        with self._sessions() as db, db.begin():
            st = restore_guard.check(db, self._clock(), run_gap=self._run_gap)
        if st.held:
            report.add("restore_hold")
        return st.held

    # ---------- 0а. анонсы вышедших статей ----------
    def prepare_announcements(self, report: RunReport) -> None:
        """Статьи, вышедшие на сайте, получают анонс в каналах, где клиент разрешил автопубликацию (crosspost.py). Сбой
        одной статьи не мешает остальным и самой публикации."""
        now = self._clock()
        try:
            with self._sessions() as db, db.begin():
                if expired := crosspost.expire(db, now):
                    report.add("announce_expired", expired)
            with self._sessions() as db:
                found = crosspost.candidates(db, now)
        except Exception as e:  # noqa: BLE001 - публикация на сайт важнее анонсов
            report.add("announce_error:" + type(e).__name__)
            return
        for client_id, article_id, channel in found:
            try:
                with self._sessions() as db, db.begin():
                    done = crosspost.prepare(db, client_id, article_id, channel, now)
            except Exception as e:  # noqa: BLE001 - в журнал только тип: текст статьи не печатаем
                report.add("announce_error:" + type(e).__name__)
                continue
            if done:
                report.add("announce_" + done)

    # ---------- 1. зависшие попытки ----------
    def recover_stale(self, report: RunReport) -> int:
        now = self._clock()
        with self._sessions() as db, db.begin():
            rows = db.execute(
                update(Publication)
                .where(Publication.status == "publishing", Publication.heartbeat_at < now - STALE_AFTER)
                .values(status="unknown", last_reason="stale_publishing", updated_at=now, **raise_alert(now=now),
                        maybe_posted=True, reconcile_after=now + RECONCILE_DELAY)  # отсчет от обнаружения: сайт мог дописывать
                .returning(Publication.id, Publication.client_id)
            ).all()
            for pub_id, client_id in rows:
                audit(db, client_id, "publication_unknown", role="system", object_id=pub_id, now=now,
                      reason="stale_publishing")
        report.add("stale_to_unknown", len(rows))
        return len(rows)

    # ---------- 2. сверка unknown ----------
    def reconcile_client(self, client_id, adapters: dict, report: RunReport) -> None:
        now = self._clock()
        with self._sessions() as db:
            rows = db.execute(
                select(Publication, Article.slug, Article.title)
                .join(Article, Article.id == Publication.article_id)
                .where(Publication.client_id == client_id, Publication.status == "unknown",
                       Publication.needs_human.is_(False), Publication.channel.in_(list(adapters)),
                       or_(Publication.reconcile_after.is_(None), Publication.reconcile_after <= now))
            ).all()
        for pub, slug, title in rows:
            adapter = adapters[pub.channel]
            if not self._may_go_on(report):  # блокировка пропала или вышел срок: к сайту больше ни одного запроса
                return
            if not adapter.auto_reconcile:  # unknown решает человек; оповещение уже ушло при переходе в unknown
                if self._set(pub, now, needs_human=True):  # иначе выборка решения 89 брала бы клиента каждый запуск
                    report.add("unknown_to_human")
                continue
            if pub.attempt_started_at is None or now < pub.attempt_started_at + RECONCILE_DELAY:
                self._set(pub, now, reconcile_after=(pub.attempt_started_at or now) + RECONCILE_DELAY)
                report.add("reconcile_wait")
                continue
            if pub.target and pub.target != fit_target(adapter.target()):
                self._unknown_needs_human(pub, now, "target_changed_since_attempt", report)
                continue
            item = Outgoing(key=pub.idempotency_key, channel=pub.channel, slug=slug, title=title, body=" ",
                            published_on=_day(now), repo_round=pub.repo_round or 0)
            try:
                result = adapter.reconcile(item, attempt_started_at=pub.attempt_started_at, now=now)
            except ReconcileTooEarly:
                self._set(pub, now, reconcile_after=pub.attempt_started_at + RECONCILE_DELAY + timedelta(minutes=1))
                report.add("reconcile_too_early")
                continue
            except Exception as e:  # ReconcileError и все неожиданное: состояние не меняем, «не найдено» не делаем
                errors = (pub.reconcile_errors or 0) + 1
                if errors >= MAX_RECONCILE_ERRORS:  # сверка не выходит (права упали, сайт закрыт): человек, а не вечный опрос
                    self._set(pub, now, reconcile_errors=errors, needs_human=True, **raise_alert(pub.attempt_id, now=now),
                              last_reason=("reconcile_failing: " + _reason(e))[:300])
                    report.add("needs_human")
                else:
                    self._set(pub, now, reconcile_after=now + RECONCILE_BACKOFF, reconcile_errors=errors,
                              last_reason=_reason(e))
                report.add("reconcile_error" if isinstance(e, ReconcileError) else "reconcile_crash")
                continue
            self._apply_reconcile(pub, result, now, report, adapter)

    # ---------- 2а. сверка окна после восстановления ----------
    def reconcile_restored(self, client_id, adapters: dict, report: RunReport) -> None:
        """Строки restore_check (могли выйти между копией базы и аварией): сверка по ключу маркера. found -> published
        без повтора; not_found -> пометка снимается, строка обычная pending; площадка без автоматической сверки,
        неоднозначный ответ, смена площадки, долгий сбой сверки -> unknown, решает человек."""
        now = self._clock()
        with self._sessions() as db:
            window = db.scalar(select(PublisherGuard.window_from).where(PublisherGuard.id == 1))
            rows = db.execute(
                select(Publication, Article.slug, Article.title)
                .join(Article, Article.id == Publication.article_id)
                .where(Publication.client_id == client_id, Publication.status == "pending",
                       Publication.restore_check.is_(True), Publication.mode == "auto",
                       Publication.channel.in_(list(adapters)),
                       or_(Publication.reconcile_after.is_(None), Publication.reconcile_after <= now))
            ).all()
        since = window or now - restore_guard.FALLBACK_WINDOW
        for pub, slug, title in rows:
            if not self._may_go_on(report):  # как в reconcile_client
                return
            adapter = adapters[pub.channel]
            if not adapter.auto_reconcile:
                self._restore_to_human(pub, now, since, "restore_window: сверку делает человек", report)
                continue
            if pub.target and pub.target != fit_target(adapter.target()):
                self._restore_to_human(pub, now, since, "restore_window: target_changed_since_attempt", report)
                continue
            item = Outgoing(key=pub.idempotency_key, channel=pub.channel, slug=slug, title=title, body=" ",
                            published_on=_day(now), repo_round=pub.repo_round or 0)
            try:
                result = adapter.reconcile(item, attempt_started_at=since, now=now)
            except ReconcileTooEarly:
                self._restore_set(pub, now, reconcile_after=since + RECONCILE_DELAY + timedelta(minutes=1))
                report.add("restore_reconcile_too_early")
                continue
            except Exception as e:  # «не найдено» из сбоя не делаем; долго не выходит: человек
                errors = (pub.reconcile_errors or 0) + 1
                if errors >= MAX_RECONCILE_ERRORS:
                    self._restore_to_human(pub, now, since, "restore_window: reconcile_failing: " + _reason(e), report)
                else:
                    self._restore_set(pub, now, reconcile_after=now + RECONCILE_BACKOFF, reconcile_errors=errors,
                                      last_reason=("restore_reconcile: " + _reason(e))[:300])
                    report.add("restore_reconcile_error")
                continue
            if result.outcome == FOUND and result.post is not None and _awaiting(result.post):
                attempt = uuid.uuid4()  # PR найден, страницы может не быть: awaiting, а не ложное «вышло» (решение 131)
                ok = self._restore_set(pub, now, status="awaiting", external_id=str(result.post.external_id)[:255],
                                       url=result.post.url[:1000], repo_blob_sha=result.post.revision or None,
                                       attempt_id=attempt, attempt_started_at=since, restore_check=False,
                                       needs_human=False, maybe_posted=True, reconcile_after=now,
                                       reconcile_errors=0, last_reason="restore_awaiting", **raise_alert(attempt, now=now))
                report.add("restore_awaiting" if ok else "reconcile_stale_row")
            elif result.outcome == FOUND and result.post is not None and _follows(adapter):
                self._restore_to_human(pub, now, since, "restore_window: published_without_awaiting", report)
            elif result.outcome == FOUND and result.post is not None:
                attempt = uuid.uuid4()
                ok = self._restore_set(pub, now, status="published", external_id=str(result.post.external_id)[:255],
                                       url=result.post.url[:1000], published_sha256=Publication.attempt_sha256,
                                       published_at=now, attempt_id=attempt, attempt_started_at=since,
                                       restore_check=False, needs_human=False,
                                       reconcile_errors=0, last_reason="restore_found", **raise_alert(attempt, now=now))
                report.add("restore_found" if ok else "reconcile_stale_row")
                if ok:
                    self._audit(pub.client_id, "publication_published", pub.id, now, via="restore_reconcile")
            elif result.outcome == NOT_FOUND:
                ok = self._restore_set(pub, now, restore_check=False, reconcile_errors=0,
                                       last_reason=restore_guard.BLOG_NOT_CHECKED if _by_page(adapter)
                                       else "restore_not_found")
                report.add("restore_not_found" if ok else "reconcile_stale_row")
            else:
                self._restore_to_human(pub, now, since, ("restore_window: " + (result.detail or result.outcome))[:300],
                                       report)

    def restored_without_adapter(self, client_id, channels: list[str], report: RunReport) -> None:
        """Строка restore_check, а площадки у клиента нет: сверить нечем (Issue #1328). Считается сбоем сверки: доступ
        могли еще не вернуть после восстановления. Не вернули за MAX_RECONCILE_ERRORS проходов: решает человек. До
        согласования и до даты статья выйти не могла, анонс канала не мог выйти раньше статьи: такие строки ждут."""
        now = self._clock()
        site = aliased(Publication)
        on_site = select(site.id).where(site.article_id == Publication.article_id, site.channel == "site",
                                        site.status == "published").correlate(Publication).exists()
        with self._sessions() as db:
            window = db.scalar(select(PublisherGuard.window_from).where(PublisherGuard.id == 1))
            rows = db.scalars(
                select(Publication).join(Article, Article.id == Publication.article_id)
                .where(Publication.client_id == client_id, Publication.channel.in_(channels),
                       or_(Publication.channel == "site", on_site), Publication.mode == "auto",
                       Publication.status == "pending", Publication.restore_check.is_(True),
                       or_(Publication.reconcile_after.is_(None), Publication.reconcile_after <= now),
                       Article.status == "approved", Article.approved_sha256 == Article.content_sha256,
                       Article.withdrawn_at.is_(None),
                       or_(Article.publish_after.is_(None), Article.publish_after <= now))).all()
        for pub in rows:
            errors = (pub.reconcile_errors or 0) + 1
            if errors >= MAX_RECONCILE_ERRORS:
                self._restore_to_human(pub, now, window or now - restore_guard.FALLBACK_WINDOW,
                                       "restore_window: no_adapter", report)
            else:
                self._restore_set(pub, now, reconcile_after=now + RECONCILE_BACKOFF, reconcile_errors=errors,
                                  last_reason="restore_reconcile: no_adapter")
                report.add("restore_no_adapter")

    def settle_manual(self, report: RunReport) -> None:
        """Ручные каналы после восстановления (restore_guard, п. 9): итог по сайту мог появиться в этом проходе."""
        try:
            with self._sessions() as db, db.begin():
                asked = restore_guard.settle_manual(db, self._clock())
        except Exception as e:  # noqa: BLE001 - сбой не держит оповещения, следующий проход повторит
            report.add("restore_manual_error:" + type(e).__name__)
            return
        if asked:
            report.add("restore_manual_to_human", asked)

    def _restore_set(self, pub, now, **values) -> bool:
        with self._sessions() as db, db.begin():
            done = bool(db.execute(
                update(Publication).where(Publication.id == pub.id, Publication.status == "pending",
                                          Publication.restore_check.is_(True))
                .values(updated_at=now, **values)).rowcount)
            if done and values.get("restore_check") is False:  # сразу: статья еще может выйти в этом же проходе
                restore_guard.settle_manual(db, now, pub.client_id)
            return done

    def _restore_to_human(self, pub, now, since, reason, report) -> None:
        """Надежной сверки нет: строка становится unknown (пост мог выйти), решает человек (content.resolve_unknown)."""
        attempt = uuid.uuid4()
        ok = self._restore_set(pub, now, status="unknown", attempt_id=attempt, attempt_started_at=since,
                               attempt_sha256=None,  # что вышло после копии, неизвестно; по этому признаку _recheck
                               maybe_posted=True, needs_human=True, restore_check=False,
                               reconcile_after=None, last_reason=reason[:300], **raise_alert(attempt, now=now))
        report.add("restore_needs_human" if ok else "reconcile_stale_row")
        if ok:
            self._audit(pub.client_id, "publication_unknown", pub.id, now, reason=reason[:300])

    def _set(self, pub, now, **values) -> bool:
        with self._sessions() as db, db.begin():
            return bool(db.execute(
                update(Publication).where(Publication.id == pub.id, Publication.attempt_id == pub.attempt_id,
                                          Publication.status == "unknown")
                .values(updated_at=now, **values)).rowcount)

    def _unknown_needs_human(self, pub, now, reason, report) -> None:
        if self._set(pub, now, needs_human=True, last_reason=reason[:300], **raise_alert(pub.attempt_id, now=now)):
            report.add("needs_human")

    def _apply_reconcile(self, pub, result, now, report, adapter=None) -> None:
        if result.outcome == FOUND and result.post is not None and _awaiting(result.post):
            ok = self._set(pub, now, reconcile_errors=0, status="awaiting", external_id=result.post.external_id[:255],
                           url=result.post.url[:1000], repo_blob_sha=result.post.revision or None, needs_human=False,
                           reconcile_after=now, last_reason="awaiting_merge")  # оповещение об unknown не снимаем
            report.add("reconciled_awaiting" if ok else "reconcile_stale_row")
            if ok:
                self._audit(pub.client_id, "publication_awaiting", pub.id, now, via="reconcile")
        elif result.outcome == FOUND and result.post is not None and _follows(adapter):
            self._unknown_needs_human(pub, now, "published_without_awaiting", report)
        elif result.outcome == FOUND and result.post is not None:
            ok = self._set(pub, now, reconcile_errors=0, status="published", external_id=result.post.external_id[:255],
                           url=result.post.url[:1000], published_sha256=pub.attempt_sha256, published_at=now,
                           needs_human=False, last_reason="reconciled_found")  # оповещение об unknown не снимаем
            report.add("reconciled_found" if ok else "reconcile_stale_row")
            if ok:
                self._audit(pub.client_id, "publication_published", pub.id, now, via="reconcile")
        elif result.outcome == NOT_FOUND:
            if pub.auto_retries_from_unknown >= MAX_AUTO_FROM_UNKNOWN:
                self._unknown_needs_human(pub, now, "not_found_again_after_auto_retry", report)
                return
            ok = self._set(pub, now, reconcile_errors=0, status="pending", attempt_id=None, attempts=0, not_before=None,
                           auto_retries_from_unknown=Publication.auto_retries_from_unknown + 1,
                           maybe_posted=False, last_reason="reconciled_not_found",
                           **raise_alert(pub.attempt_id, now=now))  # человек узнает об автоповторе
            report.add("reconciled_not_found" if ok else "reconcile_stale_row")
        elif result.outcome == AMBIGUOUS:
            self._unknown_needs_human(pub, now, ("ambiguous: " + result.detail)[:300], report)
        else:
            self._unknown_needs_human(pub, now, "reconcile_bad_outcome", report)

    def _audit(self, client_id, action, pub_id, now, **detail) -> None:
        with self._sessions() as db, db.begin():
            audit(db, client_id, action, role="system", object_id=pub_id, now=now, **detail)

    # ---------- 2б. проверка ожидающих (awaiting, решение 131) ----------
    def follow_client(self, client_id, adapters: dict, report: RunReport) -> None:
        """Строки awaiting с наступившим сроком. С доступом: состояние PR (follow), после слияния проверка файлов PR,
        живая проверка адреса и сверка версии файла. Без доступа (отключен, истек, needs_action, сменили репозиторий):
        только живая проверка адреса. Переходы условным UPDATE по status = awaiting и попытке строки."""
        now = self._clock()
        with self._sessions() as db:
            rows = db.execute(
                select(Publication, Article)
                .join(Article, Article.id == Publication.article_id)
                .where(Publication.client_id == client_id, Publication.status == "awaiting",
                       Publication.mode == "auto",
                       or_(Publication.reconcile_after.is_(None), Publication.reconcile_after <= now))
            ).all()
        for pub, art in rows:
            if not self._may_go_on(report):
                return
            adapter = adapters.get(pub.channel)
            if adapter is not None and (not _follows(adapter) or (pub.target and pub.target != fit_target(adapter.target()))):
                adapter = None  # другая площадка или сменили репозиторий: только адрес, PR этого доступа не наш
            item = Outgoing(key=pub.idempotency_key, channel=pub.channel, slug=art.slug, title=art.title, body=art.html,
                            published_on=_day(now), repo_round=pub.repo_round or 0)
            try:
                if _blog_row(pub):  # блог: подтверждение только живой страницей (Issue #620), адаптер не нужен
                    self._follow_blog(pub, art, now, report)
                elif adapter is None:
                    self._follow_address_only(pub, art, now, report)
                else:
                    self._follow_one(pub, art, adapter, item, now, report)
            except Exception as e:  # сбой одной строки не останавливает остальные
                report.add("follow_crash:" + type(e).__name__)

    def _set_awaiting(self, pub, now, **values) -> bool:
        cond = [Publication.id == pub.id, Publication.attempt_id == pub.attempt_id, Publication.status == "awaiting"]
        if "merge_tries" in values:  # счет отказов не затирает остановку, которую импорт поставил во время слияния
            cond.append(func.coalesce(Publication.merge_tries, 0) < MERGE_STOPPED)
        with self._sessions() as db, db.begin():
            return bool(db.execute(update(Publication).where(*cond).values(updated_at=now, **values)).rowcount)

    def _awaiting_to(self, pub, now, report, status: str, reason: str, **values) -> None:
        alert = status == "failed" or values.get("needs_human")
        if alert:
            values.update(raise_alert(pub.attempt_id, now=now))
        ok = self._set_awaiting(pub, now, status=status, last_reason=reason[:300], **values)
        report.add(("awaiting_" + reason if status == "awaiting" else status + "_from_awaiting") if ok
                   else "follow_stale_row")
        if ok and status != "awaiting":
            self._audit(pub.client_id, "publication_" + status, pub.id, now, reason=reason[:300], via="follow")

    def _live_ok(self, pub, title: str, fragment: str) -> str:
        try:
            return self._live(pub.url or "", title, fragment)
        except Exception:  # проверка не удалась: «нет данных»
            return live_page.NOT_READY

    def _follow_tilda_page(self, pub, art, now, report) -> None:
        """Строка awaiting канала Тильды (Issue #807): запись в потоке есть, ждем, что публичная страница откроется с нашим
        заголовком и началом текста. Версию файла сверять нечем (страницу собирает Тильда), но текст в браузер ушел только
        после проверки согласованного хеша, поэтому в published_sha256 идет хеш попытки."""
        live = self._live_ok(pub, art.title, live_page.fragment_of(art.html))
        if live == live_page.OK:
            self._awaiting_to(pub, now, report, "published", "published", published_at=now,
                              published_sha256=pub.attempt_sha256, needs_human=False, reconcile_after=None,
                              reconcile_errors=0)
            return
        waited = now - pub.attempt_started_at if pub.attempt_started_at is not None else timedelta(0)
        if waited >= TILDA_PAGE_MAX:
            self._awaiting_to(pub, now, report, "failed", "tilda_page_not_live_48h", needs_human=True, maybe_posted=True)
        elif waited >= TILDA_PAGE_ALERT and not pub.needs_human:
            self._awaiting_to(pub, now, report, "awaiting", "tilda_page_not_live_6h", needs_human=True,
                              reconcile_after=now + LIVE_RARE, reconcile_errors=0)
        else:
            step = LIVE_FAST if waited < LIVE_FAST_FOR else (LIVE_RARE if pub.needs_human else LIVE_SLOW)
            reason = pub.last_reason if pub.needs_human else (
                "tilda_page_mismatch" if live == live_page.MISMATCH else "tilda_page_wait")
            self._set_awaiting(pub, now, reconcile_after=now + step, reconcile_errors=0, last_reason=reason)
            report.add("follow_tilda_waiting")

    def _blog_live(self, pub, host: str, title: str, fragment: str) -> str:
        """Живая проверка страницы блога. Имя блога ведет на собственный адрес сервера (A или CNAME в нашу зону), а общий
        список собственных имен (`site_probe.own_hosts`) знает блоги только в процессе API (`own_sites.install`). Поэтому,
        как у IndexNow (`indexnow_service.make_fetcher`), собственный адрес разрешен ровно для этого подтвержденного имени
        (исключение решения 102), запрос только к нему."""
        if self._live_injected:
            return self._live_ok(pub, title, fragment)
        try:
            return live_page.check(pub.url or "", title, fragment, fetcher_factory=self._own_blog_fetcher(host))
        except Exception:  # noqa: BLE001 - проверка не удалась: «нет данных»
            return live_page.NOT_READY

    @staticmethod
    def _own_blog_fetcher(host: str):
        return lambda hosts: site_probe.Fetcher(allowed_hosts=frozenset(hosts), own_hosts=frozenset({host}))

    def _blog_current(self, client_id, target: str | None) -> str:
        """Имя блога из назначения строки, если этот блог клиента сейчас включен и подтвержден, иначе пусто."""
        with self._sessions() as db:
            blog = db.execute(select(ClientBlog).where(ClientBlog.client_id == client_id)).scalar_one_or_none()
            if (blog is None or not blog.enabled or blog.verified_at is None
                    or fit_target(blog_target(blog.host)) != target):
                return ""
            return blog.host.strip().lower()

    def _article_page_ok(self, c) -> bool:
        """Страница статьи отвечает перед анонсом в канал. Статья в блоге на поддомене живет на собственном адресе сервера:
        общая проверка (`page_ok`) такой адрес в процессе публикатора не пускает, поэтому запрос идет как у `_blog_live`."""
        if not self._page_ok:
            return False
        url = c.item.article_url
        with self._sessions() as db:
            target = db.scalar(select(Publication.target).join(
                Article, and_(Article.id == Publication.article_id, Article.client_id == c.client_id)).where(
                Publication.client_id == c.client_id, Publication.channel == "site", Publication.url == url,
                Article.slug == c.item.slug))
        host = self._blog_current(c.client_id, target) if (target or "").startswith("blog:") else ""
        if host and not self._live_injected:
            return live_page.check(url, fetcher_factory=self._own_blog_fetcher(host)) == live_page.OK
        return bool(self._page_ok(url))

    def _dead_own_link(self, c) -> str:
        """Страница своего сайта, на которую ведет статья и которой нет (решение 1951), или пусто."""
        dead = self._ask_own_links(c)
        if not dead:  # ждать больше нечего: недоставленное оповещение о ссылке стало бы рассказом о сбое, которого не было
            with self._sessions() as db, db.begin():
                db.execute(update(Publication).where(
                    Publication.id == c.publication_id, Publication.attempt_id == c.attempt_id,
                    Publication.last_reason.startswith(DEAD_LINK + ": ")).values(last_reason="", alert_pending=False))
        return dead

    def _ask_own_links(self, c) -> str:
        with self._sessions() as db:
            site_url = db.scalar(select(Site.url).where(Site.client_id == c.client_id)) or ""
            target, reason = db.execute(select(Publication.target, Publication.last_reason).where(
                Publication.id == c.publication_id)).one()
        waits = _WAITS_SINCE.match(reason or "")
        blog = self._blog_current(c.client_id, target) if (target or "").startswith("blog:") else ""
        urls = own_links.of(c.item.body, c.item.slug, site_url, blog)
        if not urls:
            return ""
        before = reason[waits.end():] if waits else ""
        waiting = [u for u in urls if u == before or (len(reason) == 300 and before and u.startswith(before))]  # обрезан
        return self._dead_link(urls, self._own_blog_fetcher(blog) if blog else None, waiting)

    def _wait_for_link(self, c: Claimed, dead: str, report: RunReport) -> str:
        """Запрос на площадку не уходил: строка такая, как до захвата, иначе она занимала бы место в суточном пределе.
        Разовый 404 бывает во время выкладки сайта, поэтому команде пишем со второй проверки. Срок идет с первой (ее день
        стоит в причине) и общий на все ссылки статьи: мертвые страницы могут отвечать через раз. Сбрасывает его новый
        текст (content.forget_dead_link)."""
        with self._sessions() as db:
            reason = db.scalar(select(Publication.last_reason).where(Publication.id == c.publication_id)) or ""
        now = self._clock()
        before = _WAITS_SINCE.match(reason)
        since, checks = (before[1], c.page_checks + 1) if before else (_day(now), 1)
        same = dict(target=c.prev_target, reconcile_after=c.prev_reconcile_after, page_checks=checks,
                    attempt_started_at=c.prev_attempt_started_at, attempt_sha256=c.prev_attempt_sha256)
        report.add("dead_link")
        if date.fromisoformat(_day(now)) - date.fromisoformat(since) >= LINK_MAX:
            return self._outcome(c, "failed", report, last_reason=("%s: %s" % (DEAD_LINK_STOP, dead))[:300],
                                 needs_human=True, **same)
        return self._outcome(c, "pending", report, last_reason=("%s: с %s %s" % (DEAD_LINK, since, dead))[:300],
                             attempt_id=None, not_before=now + LINK_RETRY, **same,
                             **(raise_alert(c.attempt_id, now=now) if checks == 2 else {}))

    def _follow_blog(self, pub, art, now, report) -> None:
        """Строка блога на поддомене в выгрузке (Issue #620, A12-02): страницу собирает доставка из html этой статьи в базе.
        Живая страница с заголовком и первым абзацем статьи: published с хешем отправленного html. Нет страницы 48 часов:
        одно оповещение и needs_human; строка остается awaiting и в выгрузке (failed не ставится: страница выйдет после
        починки доставки, решает человек через resolve_awaiting). Проверки: первые 2 часа раз в 15 минут, затем раз в час,
        после 7 суток раз в 6 часов. Блог выключен, не подтвержден или сменил имя: страницы не будет, одно оповещение
        blog_target_gone и needs_human; проверка возобновится, если тот же блог снова подтвердят."""
        host = self._blog_current(pub.client_id, pub.target)
        if not host or urlsplit(pub.url or "").hostname != host:
            if not (pub.needs_human and pub.last_reason == "blog_target_gone"):  # о другой причине уже могли сообщить
                self._awaiting_to(pub, now, report, "awaiting", "blog_target_gone", needs_human=True,
                                  reconcile_after=now + LIVE_RARE)
            else:
                self._set_awaiting(pub, now, reconcile_after=now + LIVE_RARE)
                report.add("follow_blog_gone")
            return
        live = self._blog_live(pub, host, art.title, live_page.fragment_of(art.html))
        if live == live_page.OK:
            self._awaiting_to(pub, now, report, "published", "blog_live", published_at=now,
                              published_sha256=pub.attempt_sha256, needs_human=False, reconcile_after=None,
                              reconcile_errors=0)
            return
        age = now - (pub.attempt_started_at or now)
        step = LIVE_FAST if age < LIVE_FAST_FOR else (LIVE_SLOW if age < LIVE_MAX else LIVE_RARE)
        # блог вернули: прежняя причина («блог выключен») больше не верна, ожидание страницы идет заново по общим правилам
        human = pub.needs_human and pub.last_reason != "blog_target_gone"
        # «нет данных» (сайт не ответил) не отменяет увиденное раньше расхождение текста
        mismatch = live == live_page.MISMATCH or (live == live_page.NOT_READY and pub.last_reason == "blog_page_mismatch")
        late = "blog_mismatch_48h" if mismatch else "blog_not_live_48h"
        if age >= LIVE_ALERT and not human:
            self._awaiting_to(pub, now, report, "awaiting", late, needs_human=True, reconcile_after=now + step)
            return
        reason = "blog_page_mismatch" if mismatch else "blog_export"
        if human:  # второго оповещения нет, но причина (и текст еще не ушедшего) идет за ответом страницы
            reason = pub.last_reason
            if reason in BLOG_LATE and live in (live_page.NOT_FOUND, live_page.MISMATCH):
                reason = late
        self._set_awaiting(pub, now, reconcile_after=now + step, needs_human=human, last_reason=reason)
        report.add("follow_blog_" + live)

    def _follow_address_only(self, pub, art, now, report) -> None:
        if (pub.target or "").startswith(TILDA_PREFIX):
            self._follow_tilda_page(pub, art, now, report)
            return
        live = self._live_ok(pub, art.title, live_page.fragment_of(art.html))
        if live == live_page.OK:  # версию файла без доступа не сверить: вышла, но не подтверждено, что согласованная
            self._awaiting_to(pub, now, report, "published", "version_unchecked", published_at=now,
                              published_sha256=None, needs_human=False, reconcile_after=None)
            return
        if pub.attempt_started_at is not None and now - pub.attempt_started_at >= LIVE_MAX:
            self._awaiting_to(pub, now, report, "failed", "awaiting_no_access_7d", needs_human=True, maybe_posted=True)
            return
        self._set_awaiting(pub, now, reconcile_after=now + LIVE_SLOW, last_reason="awaiting_no_access")
        report.add("follow_no_access")

    def _index_held(self, client_id, now) -> tuple[bool, datetime | None]:
        """Держит ли запрет решения 1344 выпуск сейчас и когда он перестал держать в последний раз."""
        with self._sessions() as db:
            return page_watch_gate.blocked(db, client_id, now), page_watch_gate.released_at(db, client_id)

    def _merge_allowed(self, pub, now) -> datetime | None:
        """Перед каждым слиянием заново: согласие клиента действует (выключение действует сразу), клиент не на паузе и
        не под остановкой обслуживания, нет запрета после восстановления, статья не снята и ее согласование действует.
        Слияние это выпуск статьи, а проверка ожидающих идет и при паузе, и при запрете (только чтение). Строку тоже
        перечитываем: импорт мог остановить автослияние (статью сняли), человек мог взять строку на себя.
        Ответ: время включения согласия (от него тоже отсчитывается окно) или None, если сливать нельзя."""
        from echo_api import repo_access  # здесь, а не наверху: модуль доступа тянет шифрование и формат
        client_id, article_id = pub.client_id, pub.article_id
        with self._sessions() as db:
            row = db.get(Publication, pub.id)
            if (row is None or row.status != "awaiting" or row.attempt_id != pub.attempt_id or row.needs_human
                    or (row.merge_tries or 0) >= MERGE_TRIES):
                return None
            client = db.get(Client, client_id)
            if client is None or client.publishing_paused_at is not None:
                return None
            if service_hold.service_hold(db, client_id, now) is not None or restore_guard.is_held(db):
                return None
            if page_watch_gate.blocked(db, client_id, now):  # новые статьи стоят (решение 1344): слияние это выпуск
                return None
            art = db.get(Article, article_id)
            if (art is None or art.client_id != client_id or art.withdrawn_at is not None or art.status != "approved"
                    or art.approved_sha256 is None or art.approved_sha256 != art.content_sha256):
                return None
            if prices.changed(db, art):
                return None
            if service_publication.service_approved(db, art) and not service_publication.authorized(db, art, now):
                return None
            if not work_access.allows(db, client_id, "merge"):
                return None
            access = repo_access.get(db, client_id)
            return access.auto_merge_at if repo_access.auto_merge_on(access) else None

    def _auto_merge(self, pub, adapter, item, now, report) -> tuple[bool, str | None, dict, datetime | None]:
        """Автослияние открытого PR (Issue #755). (шаг закончен, причина для строки, поля для записи, когда кончится
        окно ожидания). Отказы GitHub считаются в merge_tries; на MERGE_TRIES строка получает needs_human и оповещение,
        дальше сливает человек. Строку, которая ждет решения человека (needs_human: восстановление, 7 суток), не сливаем."""
        if not getattr(adapter, "auto_merge", False) or not hasattr(adapter, "merge"):
            return False, None, {}, None
        tries = pub.merge_tries or 0
        if tries >= MERGE_STOPPED:  # импорт остановил автослияние (статью сняли или изменили), в том числе до этого PR
            return False, "auto_merge_stopped", {}, None
        if tries >= MERGE_TRIES:  # отказались, владелец правил PR, у ветки правила: причина остается видна
            keep = pub.last_reason if pub.last_reason in AUTO_MERGE_REASONS else None
            return False, keep, {}, None
        if pub.needs_human:
            return False, None, {}, None
        started = pub.attempt_started_at or now
        if now - started < AUTO_MERGE_AFTER:
            return False, "auto_merge_wait", {}, started + AUTO_MERGE_AFTER
        enabled_at = self._merge_allowed(pub, now)
        if enabled_at is None:
            return False, None, {}, None
        if now - enabled_at < AUTO_MERGE_AFTER:  # согласие включили недавно: час и от включения
            return False, "auto_merge_wait", {}, enabled_at + AUTO_MERGE_AFTER

        def still_allowed() -> bool:  # перед самим слиянием еще раз: выключение во время проверок PR тоже действует
            return self._merge_allowed(pub, self._clock()) is not None

        try:
            res = adapter.merge(item, pub.external_id or "", pub.repo_blob_sha or "", allowed=still_allowed)
        except Exception as e:  # сеть или доступ: строка ждет, решит следующая проверка (сбои follow считает follow)
            report.add("auto_merge_error:" + type(e).__name__)
            return False, None, {}, None
        if res.merged:
            ok = self._set_awaiting(pub, now, reconcile_after=now, reconcile_errors=0, last_reason="auto_merged")
            report.add("auto_merged" if ok else "follow_stale_row")
            if ok:
                self._audit(pub.client_id, "publication_auto_merged", pub.id, now, pr=(pub.external_id or "")[:20])
            return True, None, {}, None
        report.add("auto_merge_" + res.code)
        if res.code in ("not_open", "pending", "not_allowed"):
            return False, None, {}, None
        if res.code == "edited":  # владелец правил PR: сливает он сам, оповещения нет
            return False, "auto_merge_edited", {"merge_tries": MERGE_TRIES}, None
        if res.code == "protected":  # у основной ветки есть правила: сливает владелец, ключ администратора их не обходит
            return False, "auto_merge_protected", {"merge_tries": MERGE_TRIES}, None
        tries += 1
        if tries >= MERGE_TRIES:
            self._awaiting_to(pub, now, report, "awaiting", "auto_merge_failed", needs_human=True, merge_tries=tries,
                              reconcile_after=now + FOLLOW_OPEN, reconcile_errors=0)
            return True, None, {}, None
        return False, "auto_merge_refused", {"merge_tries": tries}, None

    def _price_changed(self, art) -> bool:
        with self._sessions() as db:
            return prices.changed(db, art)

    def _stop_old_prices(self, db, client_id, rows, adapters, now, report) -> list:
        """Наступившие строки, где в тексте прежние цены (Issue #388), в работу не идут: у статьи снимается согласование
        и она ждет новой версии, пост канала останавливается. Команда узнает из оповещения. Прошлая отправка могла дойти:
        такую строку сначала сверяем с площадкой, а без сверки ее решает человек."""
        keep = []
        for pub, art, var in rows:
            text = art if pub.channel == "site" else var
            old = text is not None and prices.changed(db, text)
            if not old or (_recheck(pub) and adapters[pub.channel].auto_reconcile):
                keep.append((pub, art, var))
            elif site_started(db, art.id):
                self._fail_in_claim(db, pub, now, PRICE_CHANGED, report)
            elif pub.channel == "site":  # пост еще не вышедшей статьи ждет вместе с ней
                withdraw_article(db, client_id, art.slug, now=now, reason=PRICE_CHANGED)
                db.execute(update(Publication).where(Publication.id == pub.id, Publication.status == "pending")
                           .values(last_reason=PRICE_CHANGED, updated_at=now, **raise_alert(now=now)))
                report.add(PRICE_CHANGED)
        return keep

    def _follow_one(self, pub, art, adapter, item, now, report) -> None:
        try:
            fr = adapter.follow(item, pub.external_id or "")
        except Exception as e:  # сеть, права, чужой PR под номером: строка остается, долго не выходит: человек
            errors = (pub.reconcile_errors or 0) + 1
            values = dict(reconcile_errors=errors, reconcile_after=now + RECONCILE_BACKOFF)
            if errors >= MAX_RECONCILE_ERRORS and not pub.needs_human:
                values.update(needs_human=True, **raise_alert(pub.attempt_id, now=now),
                              last_reason=("follow_failing: " + _reason(e))[:300])
            self._set_awaiting(pub, now, **values)
            report.add("follow_error")
            return
        started = pub.attempt_started_at or now
        if fr.state == PR_CLOSED:  # владелец сайта отказал; новый PR только по решению человека (новый раунд)
            self._awaiting_to(pub, now, report, "failed", "pr_closed_unmerged", needs_human=True, maybe_posted=False)
            return
        if fr.state != PR_MERGED:
            age = now - started
            # запрет новых статей (решение 1344) держит PR, который сливаем мы: это не забытый PR, и сроки 7 и 14 суток
            # после запрета идут заново от его снятия. PR, который остался человеку (отказы, правка владельца), не держит
            held = False
            if getattr(adapter, "auto_merge", False):
                held, released = self._index_held(pub.client_id, now)
                held = held and not pub.needs_human and (pub.merge_tries or 0) < MERGE_TRIES
                age = now - max(started, released or started)
            if held:
                self._set_awaiting(pub, now, reconcile_after=now + FOLLOW_OPEN, reconcile_errors=0,
                                   last_reason=INDEX_HOLD)
                report.add("follow_open")
                return
            if age >= PR_OPEN_MAX:  # до автослияния: PR старше 14 суток не сливаем, а останавливаем
                self._awaiting_to(pub, now, report, "failed", "pr_open_14d", needs_human=True, maybe_posted=True)
                return
            if not pub.needs_human and (pub.merge_tries or 0) < MERGE_STOPPED and self._price_changed(art):
                self._awaiting_to(pub, now, report, "awaiting", PRICE_PR, needs_human=True, merge_tries=MERGE_STOPPED,
                                  reconcile_after=now + FOLLOW_OPEN, reconcile_errors=0)
                return
            done, note, extra, until = self._auto_merge(pub, adapter, item, now, report)
            if done:
                return
            if age >= PR_OPEN_ALERT and not pub.needs_human:
                self._awaiting_to(pub, now, report, "awaiting", "pr_open_7d", needs_human=True,
                                  reconcile_after=now + FOLLOW_OPEN, reconcile_errors=0, **extra)
            else:
                step = FOLLOW_OPEN
                if until is not None:  # окно до слияния кончается раньше обычной проверки
                    step = max(min(FOLLOW_OPEN, until - now), timedelta(minutes=1))
                self._set_awaiting(pub, now, reconcile_after=now + step, reconcile_errors=0,
                                   last_reason=PRICE_PR if pub.last_reason == PRICE_PR else
                                   note or ("pr_open_7d" if pub.needs_human else "awaiting_merge"), **extra)
                report.add("follow_open")
            return
        if not fr.files_ok:  # в слитом PR есть чужие файлы: под видом статьи слито что-то еще, решает человек
            if now - (fr.merged_at or pub.attempt_started_at or now) >= LIVE_MAX:  # человек не решил за 7 суток
                self._awaiting_to(pub, now, report, "failed", "pr_files_foreign_7d", needs_human=True,
                                  maybe_posted=True)
            elif not pub.needs_human:
                self._awaiting_to(pub, now, report, "awaiting", "pr_files_foreign", needs_human=True,
                                  reconcile_after=now + LIVE_RARE)
            else:
                self._set_awaiting(pub, now, reconcile_after=now + LIVE_RARE)
            return
        # сначала версия файла: владелец мог поправить заголовок или первый абзац в PR, тогда страницу сверяем с тем,
        # что слито (заголовок и фрагмент из файла в ветке сайта), а не с нашим текстом (иначе ложное «не вышло»)
        own = bool(pub.repo_blob_sha) and fr.base_blob == pub.repo_blob_sha
        # заголовок слитого файла не прочитан (блочный YAML, файл удален или перенесен): сверяем со своим. Проверка
        # без заголовка отвечает «вышло» на любую 200 (главная, SPA), поэтому пустым заголовком не проверяем никогда
        if own or not fr.base_title:
            live = self._live_ok(pub, art.title, live_page.fragment_of(art.html))
        else:
            live = self._live_ok(pub, fr.base_title, fr.base_fragment)
        if live == live_page.OK:
            if own:
                self._awaiting_to(pub, now, report, "published", "published", published_at=now,
                                  published_sha256=pub.attempt_sha256, needs_human=False, reconcile_after=None,
                                  reconcile_errors=0)
            else:  # владелец поправил файл в PR: вышла не согласованная версия, так и пишем
                self._awaiting_to(pub, now, report, "published", "owner_edited", published_at=now,
                                  published_sha256=None, needs_human=True, reconcile_after=None, reconcile_errors=0)
            return
        merged = fr.merged_at or started
        human = pub.needs_human   # «нужен человек» на этой строке; снимается выпуском файла после 48 часов ожидания
        released = False
        if not own and fr.base_blob:
            # решение 895, часть 5в: слитый файл не наш (правка владельца сайта), а выкладку делаем мы и она его держит
            # до решения человека в «Ждет решения» (repo_blob_approval). Сроки 48 часов и 7 суток не идут, пока ждет, и
            # отсчитываются от решения: страница не может выйти раньше, это не «сборка сайта упала»
            # Ждет дольше 48 часов: оповещение и «нужен человек» (решает очередь файлов, страница сама не выйдет).
            # Отказ человека: статья с правкой не выйдет, исход известен сразу (failed, решает человек).
            hold = self._blob_hold(pub.client_id, fr.path, fr.base_blob)
            if hold is not None and hold[0] == "pending":
                if now - merged >= LIVE_ALERT and not pub.needs_human:
                    self._awaiting_to(pub, now, report, "awaiting", "merged_held_48h", needs_human=True,
                                      reconcile_after=now + LIVE_SLOW, reconcile_errors=0)
                    return
                self._set_awaiting(pub, now, reconcile_after=now + LIVE_SLOW, reconcile_errors=0,
                                   last_reason=pub.last_reason if pub.needs_human else "merged_held")
                report.add("follow_merged_held")
                return
            if hold is not None and hold[0] == "rejected":
                self._awaiting_to(pub, now, report, "failed", "merged_held_rejected", needs_human=True,
                                  maybe_posted=False)
                return
            if hold is not None:
                merged = max(merged, hold[1])
                # человек выпустил файл в «Ждет решения» после 48 часов ожидания (merged_held_48h): это и было нужное
                # действие, «нужен человек» снимается, сроки 48 часов и 7 суток идут от решения (хвост приемки PR 1006,
                # Issue #993). Оповещение, если еще не подтверждено, остается как есть
                if hold[0] == "approved" and human and pub.last_reason == "merged_held_48h":
                    human, released = False, True
        since = now - merged
        if since >= LIVE_MAX:
            self._awaiting_to(pub, now, report, "failed", "merged_not_live_7d", needs_human=True, maybe_posted=True)
        elif since >= LIVE_ALERT and not human:
            self._awaiting_to(pub, now, report, "awaiting", "merged_not_live_48h", needs_human=True,
                              reconcile_after=now + LIVE_RARE, reconcile_errors=0)
        else:
            step = LIVE_FAST if since < LIVE_FAST_FOR else (LIVE_RARE if human else LIVE_SLOW)
            self._set_awaiting(pub, now, reconcile_after=now + step, reconcile_errors=0,
                               last_reason=pub.last_reason if human else "merged_waiting_live",
                               **({"needs_human": False} if released else {}))
            report.add("follow_merged_released" if released else "follow_merged_waiting")

    def _blob_hold(self, client_id, path: str, blob: str):
        """Состояние версии blob файла path клиента в очереди выкладки (repo_blob_approval): ("pending", None),
        (состояние позднего решения человека, его время) или None (файл не держался, обычный клиент со своим сборщиком сайта). Путь обязателен: тот же blob
        по другому пути (копия файла) к этой статье не относится."""
        if not path:
            return None
        with self._sessions() as db:
            rows = db.execute(select(RepoBlobApproval.state, RepoBlobApproval.decided_at)
                              .where(RepoBlobApproval.client_id == client_id, RepoBlobApproval.path == path,
                                     RepoBlobApproval.blob_sha == blob)).all()
        if any(st == "pending" for st, _ in rows):
            return ("pending", None)
        decided = [(at, st) for st, at in rows if at is not None]
        if not decided:
            return None
        at, st = max(decided)  # позднее решение важнее
        return (st, at)

    # ---------- 3. захват ----------
    def claim(self, client_id, adapters: dict, report: RunReport) -> Claimed | None:
        now = self._clock()
        with self._sessions() as db, db.begin():
            lock_client(db, client_id)
            client = db.get(Client, client_id, populate_existing=True)
            if client is None or client.publishing_paused_at is not None:
                report.add("paused" if client is not None else "no_client")
                return None
            if service_hold.service_hold(db, client_id, now) is not None:
                # остановка по заявке на удаление и статусу клиента (#627): ручную паузу админа это не трогает и ею не снимается
                report.add("service_hold")
                return None
            if restore_guard.is_held(db):  # запрет включили во время запуска (вручную): новых захватов нет
                report.add("restore_hold_claim")
                return None
            if not publish_pace.send_time(now):  # клиент выбран ради сверки или доставки: новых отправок ночью нет
                report.add("night")
                return None
            rows = db.execute(
                select(Publication, Article, ArticleVariant)
                .join(Article, Article.id == Publication.article_id)
                .outerjoin(ArticleVariant, ArticleVariant.id == Publication.variant_id)
                .where(Publication.client_id == client_id, Publication.status == "pending",
                       Publication.mode == "auto", Publication.channel.in_(list(adapters)),
                       Publication.restore_check.is_(False),
                       or_(Publication.not_before.is_(None), Publication.not_before <= now),
                       Article.client_id == client_id,
                       or_(and_(Article.status == "approved", Article.approved_sha256 == Article.content_sha256),
                           and_(Publication.channel == "site", Article.status == "in_review",
                                Article.source == "import", service_publication.candidate(now))),
                       Article.withdrawn_at.is_(None),
                       # клиент ждет новый текст статьи (rewrite_site.py): прежний не выпускаем
                       or_(Publication.channel != "site", ~crosspost.rewriting(Publication.article_id, "site", now)),
                       or_(Article.publish_after.is_(None), Article.publish_after <= now))
                .order_by(func.coalesce(Article.publish_after, Article.approved_at), Article.created_at,
                          Publication.channel)
                .execution_options(populate_existing=True)
            ).all()
            if rows and not work_access.allows(db, client_id, "publish"):
                report.add("work_unavailable")
                return None
            rows = self._stop_old_prices(db, client_id, rows, adapters, now, report)
            used: dict[str, int] = {}
            site_cap = publish_pace.site_limit(db, client, now) if rows else client.site_daily_limit  # решение 959
            service_enabled = any(pub.channel == "site" for pub, _, _ in rows) and service_publication.enabled(db, client_id, now)
            service_on = service_enabled and service_publication.site_allowed(db, client_id, now)
            if service_on:
                site_cap = min(site_cap, 1)
            # мало страниц в индексе Google (решение 1344)
            index_hold = bool(rows) and page_watch_gate.blocked(db, client_id, now)
            # адаптер открыт в начале прохода: клиент мог с тех пор выключить блог или выбрать другое место (решение 1429)
            moved = any(pub.channel == "site" for pub, _, _ in rows) and not self._current(
                db, client_id, "site", adapters["site"])
            for pub, art, var in rows:
                if pub.channel == "site" and moved:
                    report.add("way_changed")
                    continue
                if pub.channel == "site" and index_hold:
                    report.add("index_share_hold")
                    continue
                if pub.channel == "site" and service_enabled:
                    if not service_on:
                        report.add("service_permission_missing")
                        continue
                    # Незавершенная отправка или PR могут выйти позднее. Пока исход неизвестен,
                    # следующую статью не выпускаем даже после истечения суток.
                    open_site = db.scalar(select(Publication.id).where(
                        Publication.client_id == client_id, Publication.channel == "site", Publication.id != pub.id,
                        or_(Publication.status.in_(("publishing", "unknown", "awaiting")),
                            # у строки, вышедшей через awaiting, признак maybe_posted остается: ее исход уже известен
                            and_(Publication.maybe_posted.is_(True), Publication.status != "published"))).limit(1))
                    if open_site is not None:
                        report.add("service_site_open")
                        continue
                if pub.channel == "site" and art.status == "approved" and service_publication.service_approved(db, art):
                    if not service_publication.authorized(db, art, now):
                        report.add("service_permission_missing")
                        continue
                limit = site_cap if pub.channel == "site" else client.channel_daily_limit
                if pub.channel in crosspost.CHANNELS:
                    limit = publish_pace.channel_limit(client, site_cap)
                if pub.channel == "site" and limit == 1 and self._live_today(db, client_id, now):
                    report.add("limit")
                    continue
                since = publish_pace.busy_since(now, limit)
                if pub.channel not in used:
                    used[pub.channel] = self._used(db, client_id, pub.channel, since)
                # своя прошлая попытка, которая могла дойти, место не занимает: повтор после сверки дает не больше 1 поста
                own = 1 if pub.maybe_posted and pub.attempt_started_at and pub.attempt_started_at > since else 0
                if used[pub.channel] - own >= limit and not (
                        limit > 0 and pub.channel == "tg" and crosspost.reposted(db, pub)):
                    report.add("limit")
                    continue
                if art.status == "in_review" and not service_publication.approvable(db, art):
                    report.add("service_approval_missing")  # ждет клиента
                    continue
                adapter = adapters[pub.channel]
                max_open = getattr(adapter, "max_open", None)
                if max_open is not None and self._open_prs(db, client_id, pub.channel) >= max_open:
                    # у владельца сайта уже есть открытые PR: строка ждет (решение 131); другие каналы клиента идут
                    report.add("open_pr_limit")
                    continue
                target = fit_target(adapter.target())  # без обрезки: длинная площадка идет хешем (A-WP-01)
                if pub.target and pub.target != target:
                    self._fail_in_claim(db, pub, now, "target_changed: подключение сменили, повтор вручную", report)
                    continue
                if pub.channel != "site" and not crosspost.allows(db, pub.id, adapter.target(), now):
                    report.add("autopost_off")  # клиент не разрешал анонсы в этом канале, выключил их или сменил канал
                    continue
                built = self._build(db, client_id, pub, art, var, now)
                if built is None:
                    report.add("variant_waits_for_site")
                    continue
                if isinstance(built, str):
                    self._fail_in_claim(db, pub, now, built, report)
                    continue
                item, sha = built
                if item.images and not getattr(adapter, "supports_media", False):
                    # площадка не умеет картинки: статья ушла бы без них или со сломанными ссылками (Issue #806)
                    self._fail_in_claim(db, pub, now, "media_unsupported: площадка не принимает картинки статьи", report)
                    continue
                # первая публикация на сайт без исходного среза не идет (#377): система снимает его здесь (решение 1313),
                # когда остальные проверки пройдены: срез запечатывается навсегда
                held = site_baseline.auto_seal(db, client_id, now) if pub.channel == "site" else None
                if held is not None:
                    report.add("baseline_wait" if held == "wait" else "baseline_missing")
                    continue
                if art.status == "in_review" and not service_publication.approve(db, art, now):
                    report.add("service_approval_missing")
                    continue
                attempt_id = uuid.uuid4()
                prev = (pub.attempt_started_at, pub.attempt_sha256, pub.reconcile_after)
                recheck = _recheck(pub)  # до записи: она меняет и загруженную строку
                prev_target = pub.target
                done = db.execute(
                    update(Publication).where(Publication.id == pub.id, Publication.status == "pending")
                    .values(status="publishing", attempt_id=attempt_id, attempt_started_at=now, heartbeat_at=now,
                            attempt_sha256=sha, target=target, reconcile_after=None, needs_human=False,
                            **self._calls(db, art, pub),
                            merge_tries=case((Publication.merge_tries >= MERGE_STOPPED, Publication.merge_tries),
                                             else_=0), updated_at=now)
                ).rowcount
                if done != 1:
                    continue
                report.add("claimed")
                return Claimed(pub.id, client_id, attempt_id, now, pub.attempts, pub.page_checks, pub.channel, item,
                               sha, recheck, prev[0], prev[1], prev[2], pub.reconcile_errors,
                               pub.channel == "site" and service_publication.service_approved(db, art),
                               prev_target)
            return None

    def _current(self, db, client_id, channel: str, adapter) -> bool:
        """Способ публикации не изменился с открытия адаптера (`LiveSource.still_current`)."""
        check = getattr(self._source, "still_current", None)
        return check is None or check(db, client_id, channel, adapter)

    def _way_changed(self, c: Claimed, report: RunReport) -> str:
        """Захват отменен до отправки: строка в очереди, как до него, и достанется действующему способу. Назначение тоже
        прежнее: иначе новый способ увидел бы чужое и остановил статью (target_changed). Срок сверки (reconcile_after)
        прежний: сайт еще может дописывать прошлый пост, ранняя сверка его не найдет и статья выйдет дважды."""
        return self._outcome(c, "pending", report, last_reason="way_changed", attempt_id=None, target=c.prev_target,
                             reconcile_first=c.reconcile_first, reconcile_after=c.prev_reconcile_after,
                             attempt_started_at=c.prev_attempt_started_at, attempt_sha256=c.prev_attempt_sha256)

    @staticmethod
    def _open_prs(db: Session, client_id, channel: str) -> int:
        return db.scalar(select(func.count()).select_from(Publication).where(
            Publication.client_id == client_id, Publication.channel == channel, Publication.status == "awaiting",
            Publication.last_reason.in_(OPEN_REASONS)))

    @staticmethod
    def _live_today(db: Session, client_id, now: datetime) -> bool:
        """Статья уже вышла сегодня по Москве. Отправка могла начаться вчера: PR и сборка сайта идут часами."""
        return db.scalar(select(Publication.id).where(
            Publication.client_id == client_id, Publication.channel == "site", Publication.status == "published",
            Publication.published_at >= publish_pace.day_start(now)).limit(1)) is not None

    @staticmethod
    def _used(db: Session, client_id, channel: str, since: datetime) -> int:
        return db.scalar(select(func.count()).select_from(Publication).where(
            Publication.client_id == client_id, Publication.channel == channel,
            or_(Publication.status.in_(COUNTED), Publication.maybe_posted),
            Publication.attempt_started_at > since))

    @staticmethod
    def _calls(db, art, pub) -> dict:
        """Подпись, с которой текст уходит, и его номер: столбцы строки (post_calls.py, у статьи page_call.py)."""
        if pub.channel == "site":
            return page_call.stamp(db, art, pub)
        return {"call_text": post_calls.text_for(db, art.client_id, art.id, pub.channel, sending=True) or None,
                "post_number": post_calls.number(db, art.client_id, art.id, pub.channel, sending=True)}

    def _build(self, db, client_id, pub, art, var, now):
        """(Outgoing, sha256) или None (вариант ждет статью на сайте) или строка причины failed."""
        published_on = _day(now)
        if pub.channel == "site":
            if sha256_text(art.html) != art.html_sha256:  # текст в базе изменен мимо импорта: это не согласованная версия
                return "html_hash_mismatch"
            images = self._images(db, art)
            if isinstance(images, str):
                return images
            markdown, md_bad = self._markdown(art, images)
            calls = self._calls(db, art, pub)
            return Outgoing(key=pub.idempotency_key, channel="site", slug=art.slug, title=art.title, body=art.html,
                            published_on=published_on, content_sha256=art.html_sha256,
                            description=art.meta_description or "", repo_round=pub.repo_round or 0,
                            images=images, markdown=markdown, markdown_mismatch=md_bad,
                            segment=art.segment, service=service_topics.is_page(db, art),
                            call=calls["call_text"] or "", feed_call=calls["feed_call_text"] or "",
                            feed=db.get_one(Client, client_id).dzen_url is not None), art.html_sha256
        if var is None or var.article_id != art.id or var.approved_sha256 is None \
                or var.approved_sha256 != var.content_sha256:
            return None
        site_pub = db.scalar(select(Publication).where(Publication.article_id == art.id, Publication.channel == "site"))
        if site_pub is None or site_pub.status != "published" or not site_pub.url:
            return None
        site_url = db.scalar(select(Site.url).where(Site.client_id == client_id)) or ""
        if sha256_text(var.body) != var.body_sha256:
            return "variant_hash_mismatch"
        images, cover = (), var.cover or ""
        if var.picture_id is not None:  # картинка клиента согласована вместе с текстом (pictures.py)
            picture = db.get(DraftPicture, var.picture_id)
            if picture is None or picture.data is None or sha256_bytes(picture.data) != picture.sha256 \
                    or var.content_sha256 != post_sha(var.body_sha256, picture.sha256):
                return "variant_picture_mismatch"
            if pub.channel == "tg":
                images, cover = (pictures.image(picture),), ""
        elif pub.channel == "tg":
            images = self._images(db, art, cover_only=True)
            if isinstance(images, str):
                return images
        try:
            link = article_link(site_pub.url, pub.channel, "0" * TOKEN_LEN)
            call = post_calls.text_for(db, client_id, art.id, pub.channel, sending=True)
            body, _fits = post_calls.attach(var.body, call, pub.channel, link)
            rendered = render_variant(body, article_url=site_pub.url, site_url=site_url,
                                      key=pub.idempotency_key, channel=pub.channel, secret=self._secret)
            item = Outgoing(key=pub.idempotency_key, channel=pub.channel, slug=art.slug, title=art.title,
                            body=rendered, published_on=published_on, article_url=site_pub.url, images=images,
                            cover=cover)
        except (VariantError, ValueError) as e:
            return "variant: " + str(e)[:200]
        return item, sha256_text(rendered)

    @staticmethod
    def _markdown(art, images) -> tuple[str, bool]:
        """markdown статьи только сверенный с согласованной версией: импорт строит html из него (importer.py,
        render_markdown), поэтому тот же разбор должен дать ровно art.html (а он сверен с html_sha256). Не совпало:
        текст изменен мимо импорта (или сменились правила mdrender, тогда нужен повторный импорт), markdown не отдается,
        а канал, которому он нужен, отказывает (markdown_hash_mismatch). Имя каталога картинок `<stem>.media/` в базе не
        хранится: берем его из ссылок самого текста; совпасть с согласованным html должен хотя бы один вариант."""
        md = art.body_md or ""
        if not md:
            return "", False
        # Разбор занял бы публикатор (Issue 1706): не сверяем и адаптеру не отдаем. Отдать как сверенный нельзя: repo_format
        # снимает пустые строки по краям, и тяжелый только из-за них подмененный текст ушел бы в репозиторий клиента.
        if too_heavy(md):
            return "", True
        dims = {i.name: (i.width, i.height) for i in images}
        stems = sorted(set(_MEDIA_STEM.findall(md)))[:5] if dims else []
        for stem in stems or [None]:
            try:
                if render_markdown(md, stem=stem, media=dims or None) == art.html:
                    return md, False
            except Exception:  # noqa: BLE001 - разбор не должен ронять публикацию: считаем не сверенным
                break
        return "", True

    @staticmethod
    def _images(db, art, *, cover_only=False) -> tuple | str:
        """Картинки версии статьи из базы (кортеж Image) или строка причины failed. Байты сверяются с хешем импорта, а
        каждая ссылка `echo-media:` в html должна иметь файл в тексте: иначе статья ушла бы на площадку со сломанной картинкой.
        cover_only: только обложка (анонс в Telegram), картинки текста не читаем и не проверяем."""
        query = select(ArticleMedia).where(ArticleMedia.article_id == art.id, ArticleMedia.client_id == art.client_id)
        if cover_only:
            query = query.where(ArticleMedia.role == "cover")
        rows = db.scalars(query.order_by(ArticleMedia.role, ArticleMedia.name)).all()
        inline = {r.name for r in rows if r.role == "inline"}
        if not cover_only and any(n not in inline for n in media.names_in(art.html)):
            return "media_missing: в тексте ссылка на картинку, которой нет в базе"
        for r in rows:
            if sha256_bytes(r.data) != r.sha256:
                return "media_hash_mismatch"
        return tuple(Image(name=r.name, role=r.role, mime=r.mime, width=r.width, height=r.height, sha256=r.sha256,
                           alt=r.alt, data=bytes(r.data)) for r in rows)

    def _fail_in_claim(self, db, pub, now, reason, report) -> None:
        db.execute(update(Publication).where(Publication.id == pub.id, Publication.status == "pending")
                   .values(status="failed", needs_human=True, last_reason=reason[:300], updated_at=now,
                           **raise_alert(now=now)))
        audit(db, pub.client_id, "publication_failed", role="system", object_id=pub.id, now=now, reason=reason[:300])
        report.add("failed_before_call")

    # ---------- 4. вызов и итог ----------
    @contextmanager
    def _heartbeat(self, c: Claimed):
        """Отметка живости, пока идут проверка страницы и вызов площадки: зависшей считается только строка умершего
        процесса, а не долгий вызов (иначе второй запуск увел бы ее в unknown и после сверки выпустил дубль)."""
        stop = threading.Event()
        deadline = time.monotonic() + HEARTBEAT_MAX

        def beat():
            while not stop.wait(self._heartbeat_every) and time.monotonic() < deadline:
                try:
                    with self._sessions() as db, db.begin():
                        db.execute(update(Publication).where(Publication.id == c.publication_id,
                                                             Publication.attempt_id == c.attempt_id,
                                                             Publication.status == "publishing")
                                   .values(heartbeat_at=self._clock()))
                except Exception:  # база недоступна: строка станет unknown, это безопасная сторона
                    pass

        thread = threading.Thread(target=beat, name="publication-heartbeat", daemon=True)
        thread.start()
        try:
            yield
        finally:
            stop.set()
            thread.join(5)

    def publish_claimed(self, c: Claimed, adapter, report: RunReport) -> str:
        with self._heartbeat(c):
            return self._publish_claimed(c, adapter, report)

    def _reconcile_before_retry(self, c: Claimed, adapter, report: RunReport) -> str | None:
        """Человек сказал «не вышло» или повторил вручную после unknown: на площадке с автосверкой сначала сверка.
        Не раньше 10 минут от начала прошлой попытки и от обнаружения обрыва (сайт мог дописывать пост)."""
        started = c.prev_attempt_started_at or c.attempt_started_at
        # отправки в этой попытке не было: следующая обязана увидеть прежние признаки и снова сверить (_recheck)
        unsent = {"attempt_started_at": c.prev_attempt_started_at, "attempt_sha256": c.prev_attempt_sha256}
        earliest = max(started + RECONCILE_DELAY, c.prev_reconcile_after or started)
        now = self._clock()
        if now < earliest:
            self._finish(c, status="pending", where_status=("publishing",), attempt_id=None, not_before=earliest,
                         last_reason="reconcile_first_wait", **unsent)
            report.add("reconcile_first_wait")
            return "pending"
        try:
            result = adapter.reconcile(c.item, attempt_started_at=started, now=now)
        except Exception as e:  # сбой сверки: ничего не отправляли, вернем в очередь; долго не выходит: человек
            if c.reconcile_errors + 1 >= MAX_RECONCILE_ERRORS:
                return self._outcome(c, "failed", report, last_reason="reconcile_first_failing: " + _reason(e),
                                     reconcile_errors=c.reconcile_errors + 1, needs_human=True, **unsent)
            self._finish(c, status="pending", where_status=("publishing",), attempt_id=None,
                         not_before=now + RECONCILE_BACKOFF, reconcile_errors=c.reconcile_errors + 1,
                         last_reason="reconcile_first: " + _reason(e), **unsent)
            report.add("reconcile_first_error")
            return "pending"
        if result.outcome == FOUND and result.post is not None and _awaiting(result.post):
            return self._outcome(c, "awaiting", report, external_id=str(result.post.external_id)[:255],
                                 url=result.post.url[:1000], repo_blob_sha=result.post.revision or None,
                                 last_reason="awaiting_merge", reconcile_first=False, maybe_posted=True,
                                 reconcile_after=self._clock(), attempt_started_at=c.prev_attempt_started_at)
        if result.outcome == FOUND and result.post is not None and _follows(adapter):
            return self._outcome(c, "unknown", report, last_reason="published_without_awaiting", needs_human=True,
                                 attempt_started_at=c.prev_attempt_started_at)
        if result.outcome == FOUND and result.post is not None:
            return self._outcome(c, "published", report, external_id=str(result.post.external_id)[:255],
                                 url=result.post.url[:1000], published_sha256=c.prev_attempt_sha256 or c.sha256,
                                 published_at=now, last_reason="reconciled_found", reconcile_first=False,
                                 attempt_started_at=c.prev_attempt_started_at)
        if result.outcome != NOT_FOUND:
            return self._outcome(c, "unknown", report, last_reason=("reconcile_first: " + result.detail)[:300],
                                 needs_human=True, attempt_started_at=c.prev_attempt_started_at)
        self._finish(c, status="publishing", where_status=("publishing",), maybe_posted=False, reconcile_first=False,
                     reconcile_errors=0)
        return None  # не найдено: можно публиковать

    def _publish_claimed(self, c: Claimed, adapter, report: RunReport) -> str:
        if c.reconcile_first and adapter.auto_reconcile:
            with self._sessions() as db:  # сверка идет на площадку и меняет строку: прежний способ для нее уже не годится
                current = self._current(db, c.client_id, c.channel, adapter)
            if not current:
                return self._way_changed(c, report)
            stop = self._reconcile_before_retry(c, adapter, report)
            if stop is not None:
                return stop
        if c.channel != "site":
            try:
                page_ok = self._article_page_ok(c)
            except Exception:
                page_ok = False
            if not page_ok:  # запрос не уходил: обратно в очередь без траты попытки; 24 проверки без ответа 200: failed
                if c.page_checks + 1 >= MAX_PAGE_CHECKS:
                    return self._outcome(c, "failed", report, last_reason="article_page_not_ok_24_checks",
                                         page_checks=c.page_checks + 1)
                self._finish(c, status="pending", where_status=("publishing",), attempt_id=None,
                             page_checks=c.page_checks + 1, not_before=self._clock() + PAGE_RETRY,
                             last_reason="article_page_not_ok")
                report.add("page_not_ok")
                return "pending"
        else:
            try:
                dead = self._dead_own_link(c)
            except Exception as e:  # noqa: BLE001 - сбой самой проверки статью не держит
                print("link_check_error %s" % type(e).__name__, file=sys.stderr)
                report.add("link_check_error")
                dead = ""
            if dead:
                return self._wait_for_link(c, dead, report)
        # Повторно после сверки прошлой попытки и проверки страницы, прямо перед отправкой.
        with self._sessions() as db:
            current = self._current(db, c.client_id, c.channel, adapter)
            allowed = work_access.allows(db, c.client_id, "publish")
            old_price = False  # цены сменили, пока шла сверка: строку остановит следующий захват
            if c.channel == "site":
                pub = db.get(Publication, c.publication_id)
                art = db.get(Article, pub.article_id) if pub is not None and pub.client_id == c.client_id else None
                old_price = art is not None and prices.changed(db, art)
                if c.service_authorized:
                    client = db.get(Client, c.client_id)
                    allowed = (allowed and pub is not None and art is not None and art.client_id == c.client_id
                               and service_publication.service_approved(db, art) and pub.status == "publishing" and pub.attempt_id == c.attempt_id
                               and art.status == "approved" and art.withdrawn_at is None
                               and art.approved_sha256 == art.content_sha256
                               and art.html_sha256 == c.sha256 and sha256_text(art.html) == c.sha256
                               and client is not None and client.publishing_paused_at is None
                               and service_hold.service_hold(db, c.client_id, self._clock()) is None
                               and not restore_guard.is_held(db)
                               and service_publication.authorized(db, art, self._clock()))
            else:
                allowed = allowed and self._channel_allowed(db, c, adapter)
        if not current:
            return self._way_changed(c, report)
        if not allowed or old_price:
            return self._outcome(c, "pending", report, last_reason="work_unavailable", attempt_id=None,
                                 not_before=self._clock() + timedelta(minutes=5))
        try:
            post = adapter.publish(c.item)
        except NotSent as e:
            now = self._clock()
            if isinstance(e, NotSentFree):  # занятая учетка не тратит попытки: иначе вход человека в Тильду сжигает статью
                return self._outcome(c, "pending", report, last_reason=_reason(e), attempt_id=None,
                                     not_before=now + timedelta(seconds=120))
            if c.attempts + 1 >= MAX_ATTEMPTS:
                return self._outcome(c, "failed", report, last_reason=_reason(e), attempts=c.attempts + 1)
            pause = max(60 * 2 ** c.attempts, int(getattr(e, "retry_after", None) or 0))
            return self._outcome(c, "pending", report, last_reason=_reason(e), attempts=c.attempts + 1,
                                 attempt_id=None, not_before=now + timedelta(seconds=min(pause, 3600)))
        except Rejected as e:
            return self._outcome(c, "failed", report, last_reason=_reason(e))
        except media.MediaUnresolved:  # адаптер не смог подставить адрес картинки до отправки: ничего не ушло (docs/ARTICLE-MEDIA.md)
            return self._outcome(c, "failed", report, last_reason="media_unresolved")
        except UnknownNeedsHuman as e:  # запись есть, но отличается от отправленной: автосверка поставила бы «вышла» (решение 823)
            return self._outcome(c, "unknown", report, last_reason=_reason(e), needs_human=True,
                                 external_id=(e.external_id or None) and str(e.external_id)[:255],
                                 url=(e.url or None) and e.url[:1000])
        except Unknown as e:
            return self._outcome(c, "unknown", report, last_reason=_reason(e))
        except Exception as e:  # ошибка в коде адаптера после возможной отправки: считаем, что пост мог выйти
            return self._outcome(c, "unknown", report, last_reason=_reason(e))
        if not getattr(post, "url", ""):
            return self._outcome(c, "unknown", report, last_reason="published_without_url")
        if _awaiting(post) and getattr(adapter, "platform", "") == "tilda":
            # запись в потоке Тильды есть, страницы может не быть: первая проверка на ближайшем проходе (Issue #807)
            return self._outcome(c, "awaiting", report, external_id=str(post.external_id)[:255], url=post.url[:1000],
                                 last_reason="tilda_page_wait", reconcile_first=False, maybe_posted=True,
                                 reconcile_after=self._clock())
        if _awaiting(post) and _by_page(adapter):  # блог (Issue #620): в выгрузке, страницы нет
            def still_there(db) -> None:
                # отправка в блог и есть эта запись: выключение блога ждет ее или уже видно ей
                db.execute(select(ClientBlog.id).where(ClientBlog.client_id == c.client_id).with_for_update(read=True))
                if not self._current(db, c.client_id, c.channel, adapter):
                    raise _WayChanged

            try:
                return self._outcome(c, "awaiting", report, before=still_there,
                                     external_id=str(post.external_id)[:255], url=post.url[:1000],
                                     last_reason="blog_export", reconcile_first=False, maybe_posted=True,
                                     reconcile_after=self._clock() + LIVE_FAST)
            except _WayChanged:
                return self._way_changed(c, report)
        if _awaiting(post):  # PR открыт: страницы еще нет, «вышло» ставит только проверка ожидающих (решение 131)
            return self._outcome(c, "awaiting", report, external_id=str(post.external_id)[:255], url=post.url[:1000],
                                 repo_blob_sha=post.revision or None, last_reason="awaiting_merge",
                                 reconcile_first=False, maybe_posted=True, reconcile_after=self._clock() + FOLLOW_OPEN)
        if _follows(adapter):  # защита по умолчанию: адаптер с follow «вышло» сам не дает
            return self._outcome(c, "unknown", report, last_reason="published_without_awaiting", needs_human=True)
        dropped = {"call_text": None} if getattr(post, "call_dropped", False) else {}
        return self._outcome(c, "published", report, external_id=str(post.external_id)[:255], url=post.url[:1000], **dropped,
                             published_sha256=c.sha256, published_at=self._clock(), last_reason="published",
                             reconcile_first=False)

    def _late_alert(self, c: Claimed, url: str):
        try:
            with self._sessions() as db:
                site = alert_sites.site_names(db, [c.client_id])[c.client_id]
        except Exception:  # noqa: BLE001 - пост уже вышел: сказать о нем важнее, чем назвать сайт
            site = "сайт не прочитан"
        return publication_alert(c.client_id, site, c.item.slug, c.channel,
                                 "пост вышел, но строку уже изменили; проверьте вручную", ("Адрес", url or "нет данных"))

    def _channel_allowed(self, db, c: Claimed, adapter) -> bool:
        """Анонс прямо перед отправкой: пока проверяли страницу статьи, клиент мог выключить анонсы, поставить паузу или
        уйти под остановку, а статью могли снять."""
        client = db.get(Client, c.client_id)
        pub = db.get(Publication, c.publication_id)
        art = db.get(Article, pub.article_id) if pub is not None else None
        var = db.get(ArticleVariant, pub.variant_id) if pub is not None and pub.variant_id is not None else None
        return (client is not None and client.publishing_paused_at is None and art is not None and var is not None
                and pub.status == "publishing" and pub.attempt_id == c.attempt_id
                and art.withdrawn_at is None and var.approved_sha256 == var.content_sha256
                and service_hold.service_hold(db, c.client_id, self._clock()) is None and not restore_guard.is_held(db)
                and not prices.changed(db, var)
                and crosspost.allows(db, pub.id, adapter.target(), self._clock()))

    def _outcome(self, c: Claimed, status: str, report: RunReport, **values) -> str:
        alert = status in ("failed", "unknown")
        where = ("publishing", "unknown") if status == "published" else ("publishing",)
        if status == "unknown":
            values["reconcile_after"] = self._clock() + RECONCILE_DELAY  # от обрыва, не от начала: сайт мог дописывать
            values["maybe_posted"] = True
        if alert:
            # published не снимает неотправленное оповещение об unknown этой попытки
            values.update(raise_alert(c.attempt_id, now=self._clock()))
        values.setdefault("needs_human", False)
        ok = self._finish(c, status=status, where_status=where, **values)
        if not ok:
            report.add("late_result_" + status)
            if status == "published":  # итог своей попытки не записался: человек должен знать про пост
                self._safe_notify(self._late_alert(c, values.get("url", "")))
            return "late"
        report.add(status)
        if status in ("published", "failed", "unknown", "awaiting"):
            self._audit(c.client_id, "publication_" + status, c.publication_id, self._clock(),
                        reason=values.get("last_reason", ""))
        return status

    def _finish(self, c: Claimed, *, status: str, where_status, before=None, **values) -> bool:
        """before(db): последняя проверка в той же транзакции; ее исключение отменяет запись."""
        now = self._clock()
        with self._sessions() as db, db.begin():
            if before is not None:
                before(db)
            return db.execute(
                update(Publication).where(Publication.id == c.publication_id, Publication.attempt_id == c.attempt_id,
                                          Publication.status.in_(where_status))
                .values(status=status, updated_at=now, **values)).rowcount == 1

    # ---------- 5. оповещения ----------
    def _safe_notify(self, message: str) -> bool:
        """True только если транспорт подтвердил доставку (вернул True). Возврат False или None (stderr, неизвестный
        транспорт) и любое исключение это неудача: флаг события не снимается (A-INT-01, решение 95)."""
        try:
            return self._notify(message) is True
        except Exception:
            return False

    def send_alerts(self, report: RunReport) -> None:
        """Отправляет оповещения строк с alert_pending. Флаг снимается только после подтвержденной доставки; в одном запуске
        не больше MAX_ALERTS_PER_RUN отправок и остановка после MAX_ALERT_FAILS_IN_ROW сбоев подряд (Telegram недоступен:
        не держим блокировку запуска на таймаутах). Каждая неудача считается в строке (alert_tries) и идет в журнал службы
        отдельной строкой ALERT_UNDELIVERED с попыткой, числом неудач и возрастом. Рассылку ведет один запуск за раз
        (блокировка ALERT_LOCK): запуск, не получивший блокировку запуска (busy), и запуск после ее потери не шлют
        то же сообщение вторым."""
        with self._sessions() as lock_db:
            conn = lock_db.connection(execution_options={"isolation_level": "AUTOCOMMIT"})
            args = {"a": ALERT_LOCK[0], "b": ALERT_LOCK[1]}
            if not conn.execute(text("SELECT pg_try_advisory_lock(:a, :b)"), args).scalar():
                report.add("alert_busy")  # рассылку ведет другой запуск, неотправленное уйдет в следующем
                return
            try:
                self._send_alerts_locked(report)
            finally:
                try:
                    conn.execute(text("SELECT pg_advisory_unlock(:a, :b)"), args)
                except Exception as e:  # соединение оборвалось: блокировка снята вместе с ним
                    print("alert lock unlock: %s" % type(e).__name__, file=sys.stderr, flush=True)

    def _send_alerts_locked(self, report: RunReport) -> None:
        self._send_guard_alert(report)
        with self._sessions() as db:
            rows = db.execute(
                select(Publication.id, Publication.client_id, Publication.status, Publication.last_reason,
                       Publication.channel, Client.slug, Article.slug, Publication.auto_retries_from_unknown,
                       Publication.alert_attempt_id, Publication.alert_since, Publication.alert_tries, Site.url)
                .join(Client, Client.id == Publication.client_id).join(Article, Article.id == Publication.article_id)
                .outerjoin(Site, Site.client_id == Publication.client_id)
                .where(Publication.alert_pending.is_(True)).order_by(Publication.alert_since.nulls_first(),
                                                                     Publication.updated_at)
                .limit(MAX_ALERTS_PER_RUN)
            ).all()
        fails_in_row = 0
        for (pub_id, client_id, status, reason, channel, client_slug, article_slug, auto_retries, attempt_id, since,
             tries, site_url) in rows:
            if self._alerts_until is not None and self._monotonic() >= self._alerts_until:
                break  # медленный Telegram не доводит службу до обрыва
            code, _, page = (reason or "").partition(": ")  # у dead_link после кода стоит адрес страницы
            where = ("Страница", page.split(" ")[-1]) if code in (DEAD_LINK, DEAD_LINK_STOP) else ("Причина", reason or "нет данных")
            if status == "awaiting" or code in AWAITING_ALERTS:
                what = AWAITING_ALERTS.get(code, "ждет слияния PR в репозитории сайта")
            elif status == "unknown":
                what = "результат неизвестен, пост мог выйти; повтор только после сверки или решения человека (админка, «Ждет решения»)"
            elif status == "failed":
                what = "не опубликовано, повтор только вручную (админка, «Ждет решения»)"
            elif reason == "restore_found":
                what = ("база восстановлена из копии, сверка нашла пост, вышедший до аварии; повтора не было, "
                        "проверьте, что он один")
            elif reason == "reconciled_found":
                what = "был сбой (unknown), сверка нашла пост, повтора не было"
            elif reason == "reconciled_not_found" or status == "pending":
                what = "был сбой (unknown), сверка поста не нашла, публикация будет повторена автоматически один раз"
            elif status == "published" and auto_retries:
                what = "был сбой (unknown), сверка поста не нашла, автоповтор опубликовал пост; проверьте, что он один"
            elif status == "published":
                what = "был сбой (unknown), затем пришел итог попытки: пост опубликован; проверьте, что он один"
            else:
                what = status
            message = publication_alert(client_id, alert_sites.site_name(site_url, client_slug), article_slug, channel,
                                        what, where)
            now = self._clock()
            if not self._safe_notify(message):
                fails_in_row += 1
                report.add("alert_failed")
                self._alert_failed(pub_id, status, reason, attempt_id, since, tries, now)
                if fails_in_row >= MAX_ALERT_FAILS_IN_ROW:
                    break
                continue
            fails_in_row = 0
            age = max(0, int((now - since).total_seconds())) if since is not None else None
            with self._sessions() as db, db.begin():
                done = db.execute(update(Publication).where(Publication.id == pub_id, Publication.status == status,
                                                            _same_alert(reason),
                                                            Publication.alert_pending.is_(True))
                                  .values(alert_pending=False)).rowcount
                if done:
                    audit(db, client_id, "publication_alert_sent", role="system", object_id=pub_id, now=now,
                          attempt_id=str(attempt_id) if attempt_id else None, tries=(tries or 0) + 1,
                          age_seconds=age, status=status)
            report.add("alert_sent")
            if age is not None:
                report.counts["alert_max_age_s"] = max(report.counts["alert_max_age_s"], age)

    def _alert_failed(self, pub_id, status, reason, attempt_id, since, tries, now) -> None:
        """Отправка не подтверждена: строка помнит число неудач, журнал службы получает отдельную строку (не доставка)."""
        try:
            with self._sessions() as db, db.begin():
                db.execute(update(Publication).where(Publication.id == pub_id, Publication.status == status,
                                                     _same_alert(reason),
                                                     Publication.alert_pending.is_(True))
                           .values(alert_tries=func.least(Publication.alert_tries + 1, 32000)))
        except Exception:  # счетчик вторичен: сбой его записи не меняет, что оповещение не доставлено
            pass
        age = max(0, int((now - since).total_seconds())) if since is not None else -1
        print("ALERT_UNDELIVERED publication=%s attempt=%s tries=%d age_s=%d" % (pub_id, attempt_id, (tries or 0) + 1, age),
              file=sys.stderr, flush=True)

    def _send_guard_alert(self, report: RunReport) -> None:
        with self._sessions() as db:
            g = db.scalar(select(PublisherGuard).where(PublisherGuard.id == 1, PublisherGuard.alert_pending.is_(True),
                                                       PublisherGuard.hold_since.is_not(None)))
        if g is None:
            return
        if not self._safe_notify(hold_alert(g.hold_reason, g.window_from)):
            report.add("alert_failed")
            print("ALERT_UNDELIVERED publisher_guard hold_since=%s" % g.hold_since.isoformat(), file=sys.stderr, flush=True)
            return
        with self._sessions() as db, db.begin():
            db.execute(update(PublisherGuard).where(PublisherGuard.id == 1, PublisherGuard.hold_since == g.hold_since)
                       .values(alert_pending=False))
        report.add("alert_sent")


def _recheck(pub: Publication) -> bool:
    """Перед отправкой сверить площадку. Кроме решения человека это строка, которую отдали ему после восстановления базы:
    начало окна у нее записано, а отправки отсюда не было (attention._reopen снимает с нее запрет ручной публикации)."""
    return bool(pub.reconcile_first) or (pub.attempt_started_at is not None and pub.attempt_sha256 is None)


def _day(moment: datetime) -> str:
    """День выхода статьи по Москве: сразу после полуночи по UTC еще вчера (№1206, замечание 57)."""
    return moment.astimezone(publish_pace.MSK).date().isoformat()


BLOG_EXPORTED = ("published", "awaiting")  # строки блога в выгрузке: вышедшие и ждущие живой проверки (Issue #620)


def blog_export_rows(db: Session, client_id, host: str, *, published_only: bool = False) -> list[tuple[Article, Publication]]:
    """Статьи блога на поддомене в выгрузке (#105, решения 90, 120; Issue #620): строки публикатора этого блога в состоянии
    `published` или `awaiting` (передана в блог, живая проверка страницы еще не прошла) с согласованной текущей версией.
    Импорт не меняет хеш начатой статьи, поэтому content_sha256 и html здесь и есть переданная версия.

    `host` обязателен (решение 120): только строки, которые публикатор записал в ЭТОТ блог клиента (`target` равен
    `fit_target(blog_target(host))`, режим `auto`). Статьи, вышедшие через WordPress (`wordpress:...`), отмеченные
    человеком вручную (режим `manual`, назначения нет), записанные в блог под другим именем (смена имени) и чужие клиенты
    не попадают: дублей страниц на поддомене нет. Снятая статья (решение 84) уходит: страница блога снимется. Нет данных
    о хосте: пусто. Порядок по slug. `published_only`: только строки с подтвержденной живой страницей (IndexNow)."""
    return [tuple(r) for r in _blog_rows(db, client_id, host, published_only, Article, Publication)]


def _blog_rows(db: Session, client_id, host: str, published_only: bool, *columns) -> list:
    if not host or not host.strip():
        return []
    return list(db.execute(
        select(*columns).select_from(Article)
        .join(Publication, Publication.article_id == Article.id)
        .where(Article.client_id == client_id, Publication.client_id == client_id, Publication.channel == "site",
               Publication.mode == "auto", Publication.target == fit_target(blog_target(host)),
               Publication.status.in_(("published",) if published_only else BLOG_EXPORTED),
               Article.approved_sha256 == Article.content_sha256,
               Article.withdrawn_at.is_(None))
        .order_by(Article.slug)
    ).all())


def blog_export_map(db: Session, client_id, host: str, *, published_only: bool = False) -> dict[str, str]:
    """Карта slug -> sha256 файла статьи блога на поддомене (строки `blog_export_rows`). Генератор берет из выгрузки текстов
    (`echo_api.blog articles`) только статьи, чей хеш совпал с картой: выгрузки читаются двумя запросами, и статья,
    сменившаяся между ними, в блог не попадает."""
    return dict(tuple(r) for r in _blog_rows(db, client_id, host, published_only, Article.slug, Article.content_sha256))


def blog_export_state(db: Session, client_id, host: str) -> tuple[dict[str, str], str]:
    """(карта `blog_export_map`, подпись данных статей блога). Подпись меняется с любой колонкой статьи или строки
    публикатора, поэтому новое поле выгрузки `articles` в нее попадает само; лишняя смена стоит одной пересборки блога.
    Сумму считает база: тексты в память не читаются (Issue #634, A10-10)."""
    row = func.md5(literal_column("article::text").concat(literal_column("publication::text")))
    rows = _blog_rows(db, client_id, host, False, Article.slug, Article.content_sha256, row)
    return {slug: sha for slug, sha, _ in rows}, sha256_text("\n".join(r[2] for r in rows))
