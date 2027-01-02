"""Настройка сайта под ключ (Issue #1207, docs/SITE-SETUP.md): от подключенного Яндекса до «данные идут».

Один проход (`run`) делает все, что можно сделать сейчас, и записывает, что нужно от человека:
1. счетчик Метрики: берет подходящий, найденный на сайте или создает новый (право metrika:write и выключатель
   ECHO_METRIKA_WRITE=on, иначе просит создать самому);
2. Вебмастер: берет сайт из аккаунта или добавляет, читает код подтверждения, запускает проверку, когда код на сайте;
3. код на сайте: блог на нашем поддомене, плагин Echo AI на WordPress, запрос на изменение в репозиторий GitHub (нужно
   отдельное согласие, сливает владелец); у остальных движков готовые значения и инструкция;
4. наблюдение: сервер сам смотрит главную страницу и числа Метрики с растущим промежутком и общим сроком.

Правила:
- Без согласия (`site_setup.consent_*`, список действий для этого хоста) ничего не создается, не пишется и сайт ради
  настройки не читается. Перед каждой внешней записью согласие, сайт, остановка клиента (service_hold) и аренда прохода
  перечитываются (`Pass.guard`); время берется в этот момент, а не в начале прохода.
- Строка журнала (`site_setup_op`) фиксируется до внешней записи (sent). Исход неизвестен: unknown, решает чтение,
  запись вслепую не повторяется. Сбой до записи операцией не считается: следующий проход попробует снова.
- База восстановлена из копии (`restore_guard.outbound_block`): до решения человека ни прохода, ни записи, ни отмены.
- Блокировок базы на время сети нет. Один проход на сайт: аренда с меткой, условный UPDATE.
- Отмена (`undo`) возвращает только то, что поставили на сайт мы и что с тех пор не изменилось. От срока и отзыва
  согласия не зависит. Созданное в аккаунте клиента (счетчик, сайт в Вебмастере) не удаляется.
- Подключение по ссылке (поля delegated_domain и write_consent_at, решение 1241): в аккаунт клиента пишем только с
  write_consent_at и только для этого имени: сайт в Вебмастер, а счетчик Метрики, если у доступа есть и право
  metrika:write (его просит только кнопка со словами про счетчик, решение 1284). Если связь аккаунта с сайтом не
  доказана (`_unproven`), сначала сотрудник подтверждает, что это аккаунт клиента (`account_checked`). Подтверждение
  привязано к аккаунту и к другому аккаунту не переходит.
- GA4 не создается и на сайт не ставится (решения 802 и 1044). Search Console добавляет отдельный модуль google_site
  (#343, #357), здесь только его события и обход. Правка записей клиента это другой механизм (site_edit,
  решение 109), он не используется.
Журнал службы: id клиента и короткие коды, без номеров, адресов и ответов сервисов."""
import hashlib
import io
import logging
import os
import sys
import threading
import time
import uuid
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Any, NoReturn
from zoneinfo import ZoneInfo

from sqlalchemy import cast, func, or_, select, text, update
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from echo_api import (
    access_invites,
    access_providers,
    blog,
    connections,
    crypto,
    first_collect,
    job_health,
    lead_goals,
    repo_access,
    resource_match,
    service_hold,
    site_check,
    wp_credentials,
)
from echo_api import auth_service as svc
from echo_api import github_app as app_gh
from echo_api import webmaster as wm
from echo_api import yandex_oauth as y
from echo_api.models import AppUser, ArticleReadingWeek, AuditLog, Client, Membership, Site, SiteSetup, SiteSetupOp, now
from echo_api.publishing import restore_guard, site_template
from echo_api.publishing.wordpress import EditError, WordPressAdapter
from echo_api.yandex_api import MAX_ITEMS, UIN_RE, ApiError, clean_text, host_of

log = logging.getLogger("echo_api.site_setup")

CONSENT_VERSION = "2027-01-02.2"  # меняется вместе с любым текстом CONSENT: прежнее согласие новых действий не дает
# прежние версии, где прежние действия значат то же: новые назвали отправку карты сайта (решение 1786) и просьбы
# Яндексу зайти на страницу (решение 2150), а они уходят у всех и без нового нажатия, либо добавили отдельное действие
# (counter_reading, counter_goals), которого в прежнем согласии нет. Поэтому законченную настройку не раскрываем и
# «Разрешить» заново не просим
SAME_CONSENT = frozenset({"2026-12-23.1", "2026-12-28.1", "2026-12-30.1", "2027-01-02.1"})
READING, GOALS = "counter_reading", "counter_goals"
# с этого времени страница клиента по ссылке называет эту настройку: согласие раньше на нее не распространяется.
# Позже выката с запасом: данное между ними спросим еще раз, а лишнего не засчитаем
SAID = {READING: datetime(2027, 1, 4, tzinfo=UTC), GOALS: datetime(2027, 1, 5, tzinfo=UTC)}
CONSENT = {
    "counter_create": ("Создать счетчик Метрики в подключенном аккаунте Яндекса, если подходящего нет. "
                       "Вебвизор будет выключен."),
    READING: ("Включить в счетчике Метрики этого сайта учет чтения статей (контентную аналитику) и выбрать разметку, "
              "которой размечены ваши статьи. Остальные настройки счетчика не меняем."),
    GOALS: ("Создать в счетчике Метрики этого сайта цели «отправка формы» и «переход в мессенджер», если целей для "
            "заявок в нем нет. По ним считаем заявки. Ваши цели не меняем."),
    "webmaster_add": ("Добавить сайт в Вебмастер подключенного аккаунта Яндекса, подтвердить права на него, "
                      "отправлять туда карту сайта и просить Яндекс зайти на новые и исправленные страницы."),
    "install_blog": "Поставить счетчик на ваш блог, который ведет Echo AI.",
    "install_wordpress": "Передать номер счетчика и код подтверждения плагину Echo AI на вашем WordPress.",
    "install_repo": ("Отправить в репозиторий сайта из отдельной ветки echo-setup/… запрос на изменение шаблона: код "
                     "счетчика и код подтверждения. "
                     "На сайт он попадет, только когда вы его примете."),
    "counter_new": "Создать новый счетчик, хотя на сайте может стоять другой, к которому у вас нет доступа.",
    "account_checked": "Доступ дал клиент: я узнал его логин Яндекса или спросил у него самого.",
}
ACCOUNT_CHECKED = "account_checked"
# в общее согласие не входят, человек отмечает их отдельно
SEPARATE = ("install_repo", "counter_new", ACCOUNT_CHECKED)
LINK_ACTIONS = frozenset(("webmaster_add",))  # запуск согласием клиента: счетчику нужен и сотрудник
INSTALL = ("install_blog", "install_wordpress", "install_repo")

LEASE = timedelta(minutes=15)  # проход: проба до 33 с, до десяти вызовов Яндекса по 20 с, WordPress или GitHub до 100 с
DEADLINE = timedelta(days=30)  # дольше сами не смотрим: expired, кнопка «Продолжить»
DELAYS = (120, 600, 1800, 3600, 3 * 3600, 6 * 3600, 12 * 3600, 24 * 3600)  # секунд до следующего прохода без перемен
SOON = 60  # секунд: исход записи неизвестен или занят лимит частоты
SOON_CHECKS = 5  # столько проходов подряд, дальше обычный промежуток
HELD_DELAY = timedelta(hours=6)  # клиент остановлен (service_hold)
RESTORE_DELAY = timedelta(minutes=10)  # база восстановлена из копии: ждем решения человека, потом продолжаем сразу
RECONCILE_AFTER = timedelta(minutes=15)  # счетчика нет в списке дольше этого после обрыва: он не создан
CREATE_PER_DAY = 3  # начатых созданий счетчика на сайт за сутки
CHECK_INTERVAL = 30  # секунд между нажатиями «Проверить сейчас»
DATA_DAYS = 7  # за сколько дней смотрим визиты
RENEWED = "access_renewed"  # в after операции: после нее доступ к Яндексу дали заново, прежний отказ не помеха
REFUSALS = 2  # отказов записи в плагин за сутки: дальше просим человека, а не повторяем
# причины install_code, которые говорят о самом счетчике: его работающего кода на сайте сейчас не видно
COUNTER_REASONS = ("other_site", "site_unknown", "inactive", "unread", "truncated", "not_determined", "hidden")
BLOG_LAG = "blog_old_counter"  # в блоге номер, который поставили мы, а у сайта уже другой счетчик
OTHER_ADDRESS = "counter_other_address"  # код счетчика на сайте работает, а в Метрике он заведен для другого адреса
STAFF_NEEDS = (BLOG_LAG, OTHER_ADDRESS, "close_repo_pr")  # разбирает сотрудник: клиент на своей странице их не видит
PLUGIN_STOPS = ("install_plugin", "allow_plugin", "plugin_blocked", "plugin_other_values")  # плагин значения не принял
DOMAINS_MAX = 1000  # адресов в отчете общего счетчика; больше бывает только от подделанных визитов
HIDDEN_AFTER = 3  # проходов подряд код поставлен, а на главной его нет: просим проверить кэш
JOURNAL_LIMIT = 30
MAX_CHOICES = 10
MSK = ZoneInfo("Europe/Moscow")
SWEEP_INTERVAL, SWEEP_FIRST, SWEEP_BATCH, WORKERS = 60, 45, 50, 3
OPEN = ("sent", "unknown")
PLUGIN_DIR = Path(__file__).parent / "assets" / "wp-plugin" / "echo-ai-connect"


class Refused(Exception):
    """Запрос кабинета отклонен. code для кабинета, status HTTP."""

    def __init__(self, code: str, status: int = 409, retry_after: int | None = None):
        super().__init__(code)
        self.code, self.status, self.retry_after = code, status, retry_after


class Stopped(Exception):
    """Дальше писать нельзя: согласие отозвано, сайт сменился, клиент остановлен или аренду взял другой проход."""


class AccessLost(Exception):
    """Яндекс отверг токен: причина уже записана, дальше этот проход к Яндексу не ходит."""


class Deps:
    """Внешние вызовы прохода. Тесты подменяют (настоящих запросов нет)."""

    @staticmethod
    def factory():
        from echo_api.database import session_factory

        return session_factory()

    @staticmethod
    def yandex():
        from echo_api.gateway import YandexGateway
        from echo_api.yandex_api import YandexApi

        return YandexGateway(), YandexApi()

    @staticmethod
    def probe(url: str) -> dict:
        return site_check.run_probe(url)

    @staticmethod
    def wordpress(creds):
        # секрет метки записей здесь не нужен: адаптер только читает и пишет значения плагина
        return WordPressAdapter(creds, marker_secret=os.urandom(32))

    @staticmethod
    def repo(token: str, repo: str):
        return site_template.TemplateRepo(site_template.GitHubClient(token, repo))

    @staticmethod
    def github_app():
        return app_gh.get_gateway()

    @staticmethod
    def collect(client_id, sources) -> None:
        first_collect.safely(client_id, sources)


class Runner:
    def __init__(self, workers: int = WORKERS):
        self._pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="site-setup")

    def submit(self, fn) -> None:
        self._pool.submit(fn)


class InlineRunner:
    """Для тестов: выполняет сразу."""

    def submit(self, fn) -> None:
        fn()


_runner = Runner()
_deps = Deps()
_queue_lock = threading.Lock()
_queued: set = set()  # клиенты, чей проход уже ждет потока в этом процессе
passes = job_health.Passes()  # итоги проходов для `job_health`


def get_runner():
    return _runner


def get_deps():
    return _deps


# ---------- общее ----------

def site_of(db: Session, client_id) -> Site | None:
    return db.scalar(select(Site).where(Site.client_id == client_id))


def setup_of(db: Session, client_id, lock: bool = False) -> SiteSetup | None:
    query = select(SiteSetup).where(SiteSetup.client_id == client_id)
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    return db.scalar(query)


def _seconds(value: timedelta):
    return text("interval '%d seconds'" % int(value.total_seconds()))


def _take_lease(db: Session, site_id) -> uuid.UUID | None:
    """Аренда прохода или отмены (условный UPDATE по часам базы): None, если ее держит другой."""
    token = uuid.uuid4()
    done = db.execute(update(SiteSetup).where(
        SiteSetup.site_id == site_id, or_(SiteSetup.lease_until.is_(None), SiteSetup.lease_until < func.now()))
        .values(lease_token=token, lease_until=func.now() + _seconds(LEASE))).rowcount
    db.commit()
    return token if done == 1 else None


def _choices(counters: list) -> list[dict]:
    """Счетчики для выбора человеком: номер, название и адрес из Метрики."""
    return [{"id": str(c["id"]), "name": clean_text(c["name"], 100) or "", "site": clean_text(c["site"], 255) or ""}
            for c in counters[:MAX_CHOICES]]


def _account_mark(conn) -> str:
    """Какой аккаунт Яндекса отвечал: сверка по другому аккаунту ложно сказала бы «счетчика нет». Сам id не хранится."""
    return hashlib.sha256(("%s:%s" % (conn.id, conn.provider_uid)).encode()).hexdigest()[:16]


def _by_link(conn) -> bool:
    """Доступ дал клиент по ссылке, а не владелец проекта своим аккаунтом."""
    return conn is not None and conn.delegated_domain is not None


def _may_write_account(conn, setup: SiteSetup) -> bool:
    """Можно ли добавлять в аккаунт клиента. Обычное подключение: кнопка владельца проекта. Подключение по ссылке:
    только с согласием на запись и только для сайта, названного в ссылке."""
    if not _by_link(conn):
        return setup.consent_source == "owner"
    return conn.write_consent_at is not None and host_of(conn.delegated_domain) == setup.host


def setting_granted(conn, setup: SiteSetup, action: str) -> bool:
    """Дано ли право менять настройки счетчика. По ссылке: только согласием, при котором эта настройка уже названа."""
    return (y.WRITE_SCOPE in conn.scopes.split() and _may_write_account(conn, setup)
            and (not _by_link(conn) or conn.write_consent_at >= SAID[action]))


def setting_block(db: Session, client_id, subject: str, action: str) -> str | None:
    """Почему нельзя сделать action (READING, GOALS) в готовом счетчике subject, или None: можно. Остановленная по сроку
    настройка не мешает: согласие действует, пока его не сняли."""
    conn, site, setup = connections.get(db, client_id), site_of(db, client_id), setup_of(db, client_id)
    if service_hold.is_held(db, client_id) or restore_guard.outbound_block(db) is not None:
        return "hold"
    if conn is None or conn.status != "active" or site is None or str(site.metrika_counter_id or "") != subject:
        return "access"
    if (setup is None or setup.status == "off" or setup.host != host_of(site.url)
            or action not in setup.consent_actions or _unproven(db, conn, site, setup)):
        return "consent"
    return None if y.write_enabled() and setting_granted(conn, setup, action) else "grant"


def _reading_off(db: Session, client_id, counter) -> bool:
    """Последнее ночное чтение: счетчик статей не считает, и причина в его настройке (article_reading.CONTENT_OFF)."""
    last = db.scalar(select(ArticleReadingWeek).where(
        ArticleReadingWeek.client_id == client_id, ArticleReadingWeek.subject == str(counter))
        .order_by(ArticleReadingWeek.attempted_at.desc()).limit(1))
    return last is not None and (last.error == "content_off" or last.status == "ok" and last.publisher is False)


def _lacks_goals(db: Session, site: Site) -> bool:
    """Последний сбор смотрел цели счетчика, и считать заявки не по чему. Наши цели удалил человек: так и надо."""
    return (lead_goals.state(site) in (lead_goals.NO_GOALS, lead_goals.UNCLEAR)
            and db.scalar(select(SiteSetupOp.id).where(
                SiteSetupOp.site_id == site.id, SiteSetupOp.action == GOALS, SiteSetupOp.status == "done",
                SiteSetupOp.resource == str(site.metrika_counter_id)).limit(1)) is None)


def _unproven(db: Session, conn, site: Site, setup: SiteSetup | None) -> bool:
    """Доступ по ссылке, связь аккаунта с сайтом не доказана, и сотрудник еще не подтвердил, чей это аккаунт.
    Что доказывает связь, решает access_providers.unproven (решение 1241)."""
    return (access_providers.unproven(db, conn, site)
            and (setup is None or setup.account_mark != _account_mark(conn)))


def _lock_people(db: Session, client_id, user_id) -> None:
    """Строки человека и клиента до остальных. Порядок блокировок во всем кабинете: человек, клиент, ссылка,
    подключение, сайт (решение 1241, п. 5). Вставка в журнал сама берет их через внешние ключи, но в своем порядке."""
    for model, key in ((AppUser, user_id), (Client, client_id)):
        if key is not None:
            db.execute(select(model.id).where(model.id == key).with_for_update(read=True, key_share=True))


def _finish_op(db: Session, op_id, expect: tuple, status: str, **values) -> bool:
    values.setdefault("error", None)
    values["finished_at"] = func.now() if status in ("done", "failed") else None
    done = db.execute(update(SiteSetupOp).where(SiteSetupOp.id == op_id, SiteSetupOp.status.in_(expect)).values(
        status=status, updated_at=func.now(), **values)).rowcount
    db.commit()
    return done == 1


def _last_op(db: Session, site_id, host: str, action: str) -> SiteSetupOp | None:
    return db.scalar(select(SiteSetupOp).where(SiteSetupOp.site_id == site_id, SiteSetupOp.host == host,
                                               SiteSetupOp.action == action)
                     .order_by(SiteSetupOp.created_at.desc()).limit(1).execution_options(populate_existing=True))


def _put_by_us(db: Session, site_id, host: str, number: int) -> bool:
    """Номер в блоге поставили мы: последняя выполненная запись этого сайта и адреса именно с ним."""
    last = db.scalar(select(SiteSetupOp.after).where(
        SiteSetupOp.site_id == site_id, SiteSetupOp.host == host, SiteSetupOp.action == "install_blog",
        SiteSetupOp.status == "done").order_by(SiteSetupOp.created_at.desc()).limit(1))
    return last is not None and last.get("metrika_id") == str(number)


def _open_blog(db: Session, client_id):
    """Включенный блог с подтвержденным доменом или None."""
    row = blog.get(db, client_id)
    return row if row is not None and row.enabled and row.verified_at is not None else None


def _blog_lag(db: Session, client_id, site: Site) -> str | None:
    """Прежний номер, который мы поставили в блог, а у сайта уже выбран другой счетчик. None: расхождения нет или номер
    вписал человек. Чужой ли сам счетчик сайта, здесь не видно: это знает проход."""
    row = _open_blog(db, client_id)
    if (row is None or row.metrika_id is None or site.metrika_counter_id in (None, row.metrika_id)
            or not _put_by_us(db, site.id, host_of(site.url), row.metrika_id)):
        return None
    return str(row.metrika_id)


# ---------- проход ----------

class _Watched:
    """Клиент Яндекса, который запоминает в проходе временный отказ: проход его переживает молча, а `job_health` должен
    знать (Issue #1811)."""

    def __init__(self, api, owner):
        self._api, self._owner = api, owner

    def __getattr__(self, name):
        found = getattr(self._api, name)

        def call(*args, **kwargs):
            try:
                return found(*args, **kwargs)
            except ApiError as e:
                if e.code in ("unavailable", "rate_limited"):
                    self._owner.refused = True
                raise

        return call


class Pass:
    def __init__(self, deps, client_id, site: Site, setup: SiteSetup, lease: uuid.UUID):
        self.deps, self.factory = deps, deps.factory()
        self.client_id, self.site_id, self.lease = client_id, site.id, lease
        self.url, self.host = site.url, setup.host
        self.actions, self.consent_at = frozenset(setup.consent_actions), setup.consent_at
        self.role, self.user_id = "client" if setup.consent_source == "owner" else "link", setup.consent_by
        self.checks, self.next_at = setup.checks, setup.next_at
        self.account = None  # отметка аккаунта Яндекса, чьи ответы собрал проход
        self.needs: list[dict] = []
        self.progress = self.soon = False
        self.refused = False  # Яндекс временно отказал хотя бы раз: проход в `job_health` не удался
        self.unsettled = False  # судьбу нашего запроса на изменение узнать не вышло: «готово» не пишем
        self.view = None  # свежая проба главной или None (нет данных)
        self.token = self.conn = None
        self.token_enc: Any = None  # шифртекст этого же токена
        self.api: Any = None  # клиент Яндекса (в тестах поддельный)
        self.counter: int | None = site.metrika_counter_id
        self.uin = self.wm_state = None
        self.wm_waiting = False  # код подтверждения еще не получен, но может появиться
        self.code_seen = self.data_seen = False
        self.ours = False  # счетчик точно относится к этому сайту: его номер можно ставить
        self.lacking = False  # проход сам считает, что нашего номера на сайте нет
        self.stranger: str | None = None  # причина, по которой номер не ставим: other_site или site_unknown
        self.data_known = False  # Метрика ответила: ноль визитов это ноль, а не сбой
        self.no_access = False  # выбранный счетчик аккаунту не виден: на сайт и в блог его номер не несем
        self.hidden = bool(setup.data_seen_at and not setup.code_seen_at)  # визиты шли, а кода на главной не видели

    # --- служебное ---

    def need(self, code: str, **detail) -> None:
        if all(n["code"] != code for n in self.needs):
            self.needs.append({"code": code, **detail})

    def unread(self) -> None:
        """Главная не прочитана. Нет https при живом http: причина другая, и чинят ее на хостинге."""
        self.need("site_no_https" if self.view and self.view.get("no_https") else "site_closed")

    def guard(self, action: str | None = None) -> None:
        """Прямо перед внешней записью: аренда наша, согласие на это действие действует, сайт тот же, клиент не
        остановлен. Аренда продлевается. Иначе Stopped, ничего не пишем."""
        with self.factory() as db:
            row = db.execute(update(SiteSetup).where(
                SiteSetup.site_id == self.site_id, SiteSetup.lease_token == self.lease, SiteSetup.status == "active")
                .values(lease_until=func.now() + _seconds(LEASE))
                .returning(SiteSetup.consent_actions, SiteSetup.host)).first()
            url = db.scalar(select(Site.url).where(Site.id == self.site_id, Site.client_id == self.client_id))
            held = service_hold.is_held(db, self.client_id) or restore_guard.outbound_block(db) is not None
            db.commit()
        if (row is None or row.host != self.host or url != self.url or held
                or (action is not None and action not in row.consent_actions)):
            raise Stopped()

    def ask_access(self, code: str, **extra) -> None:
        """Нужно действие в аккаунте Яндекса. Доступ по ссылке: в аккаунте клиента, сотрудник свой не подключает."""
        self.need(code, **extra, **({"link": True} if _by_link(self.conn) else {}))

    def same_account(self, db: Session) -> bool:
        """Подключен ли все еще тот аккаунт Яндекса, который отвечал. Ответ прежнего к новому не относится."""
        conn = connections.get(db, self.client_id)
        return self.account == (None if conn is None or conn.status == "revoked" else _account_mark(conn))

    def lock_site(self, db: Session) -> Site:
        """Строка сайта перед записью в нее ответа Яндекса: адрес и аккаунт прежние, иначе Stopped. Смена аккаунта
        меняет строку сайта в своей транзакции (connections.save_tokens), поэтому блокировки сайта достаточно."""
        site = db.scalar(select(Site).where(Site.id == self.site_id, Site.client_id == self.client_id)
                         .with_for_update().execution_options(populate_existing=True))
        if site is None or site.url != self.url or not self.same_account(db):
            raise Stopped()
        return site

    def may_write(self) -> bool:
        """Разрешена ли запись в аккаунт клиента; нет: просим согласие. Подключение перечитывается: пока шли вызовы, его
        могли отключить или заменить другим аккаунтом, тогда прежним токеном не пишем."""
        with self.factory() as db:
            setup, conn = db.get(SiteSetup, self.site_id), connections.get(db, self.client_id)
            if setup is None or setup.status != "active" or conn is None or not self.same_account(db):
                raise Stopped()
            if _may_write_account(conn, setup):
                return True
        self.need("write_consent")
        return False

    def may_create(self) -> bool:
        """Можно ли создать счетчик в этом аккаунте. Подключение перечитывается, как в may_write: пока шли вызовы,
        доступ могли дать заново. Права новой строки к прежнему токену не относятся: пишет следующий проход, сразу."""
        with self.factory() as db:
            setup, conn = db.get(SiteSetup, self.site_id), connections.get(db, self.client_id)
            if setup is None or setup.status != "active" or conn is None or not self.same_account(db):
                raise Stopped()
            if conn.access_token_enc != self.token_enc:
                self.soon = True
                return False
            if _may_write_account(conn, setup) and y.WRITE_SCOPE in conn.scopes.split():
                return True
        self.ask_access("grant_counter_write")
        return False

    def open_op(self, action: str, before: dict, after: dict) -> uuid.UUID | None:
        """Строка журнала до внешней записи. None: незаконченная операция этого вида уже есть."""
        with self.factory() as db:
            _lock_people(db, self.client_id, self.user_id)
            op = SiteSetupOp(client_id=self.client_id, site_id=self.site_id, host=self.host, action=action,
                             status="sent", before=before, after=after, actor_role=self.role,
                             actor_user_id=self.user_id)
            db.add(op)
            try:
                db.commit()
            except IntegrityError:
                db.rollback()
                return None
            return op.id

    def finish_op(self, op_id, status: str, **values) -> None:
        with self.factory() as db:
            _finish_op(db, op_id, OPEN, status, **values)
        if status == "done":
            self.progress = True

    def last_op(self, action: str) -> SiteSetupOp | None:
        """Последняя операция вида. sent при нашей аренде оставил оборванный проход: исход неизвестен."""
        with self.factory() as db:
            op = _last_op(db, self.site_id, self.host, action)
            if op is not None and op.status == "sent":
                _finish_op(db, op.id, ("sent",), "unknown", error="interrupted")
                op = _last_op(db, self.site_id, self.host, action)
            if op is not None:
                db.expunge(op)
            return op

    # --- шаги ---

    def work(self) -> None:
        if not self.connect():
            return
        self.probe()
        try:
            if not self.account_known():
                return
            self.find_counter()
            self.webmaster()
            self.data()
            self.settings()
        except AccessLost:
            return
        self.install()
        self.needs.sort(key=lambda n: n["code"] == BLOG_LAG)  # сначала сайт, потом блог

    def connect(self) -> bool:
        gateway, api = self.deps.yandex()
        self.api = _Watched(api, self)
        with self.factory() as db:
            conn = connections.get(db, self.client_id)
            if conn is None or conn.status == "revoked":
                self.need("connect_yandex")
                return False
            self.conn, self.account = conn, _account_mark(conn)
            if conn.status != "active":
                self.ask_access("reconnect_yandex")
                return False
            try:
                self.token, self.token_enc = connections.access(db, conn, gateway)
            except connections.TemporaryError:
                self.soon = self.refused = True
                return False
            except crypto.KeyUnavailable:
                raise
            except (y.OAuthError, crypto.CryptoError):
                self.ask_access("reconnect_yandex")
                return False
            db.refresh(conn)
            db.expunge(conn)
            return True

    def read(self, call, *args):
        """Чтение из Яндекса. Токен отвергнут: одно обновление и повтор, только потом «нужно действие» (решение 45)."""
        try:
            return call(self.token, *args)
        except ApiError as e:
            if e.code != "token_rejected":
                raise
        with self.factory() as db:
            conn = connections.get(db, self.client_id)
            if conn is None or not self.same_account(db):
                raise Stopped()
            try:
                token, enc = connections.refresh(db, conn, self.deps.yandex()[0],
                                                 lambda c: c.access_token_enc == self.token_enc)
            except connections.TemporaryError:
                self.refused = True
                raise ApiError("unavailable") from None  # токен отвергнут, но обновить его пока нечем: ждем
            except crypto.KeyUnavailable:
                raise
            except (y.OAuthError, crypto.CryptoError):
                db.rollback()  # строку подключения могли оставить заблокированной
                self.lost()
            db.refresh(conn)
            if not self.same_account(db):
                raise Stopped()
            db.expunge(conn)
        self.conn, self.token, self.token_enc = conn, token, enc
        try:
            return call(self.token, *args)
        except ApiError as e:
            if e.code != "token_rejected":
                raise
        self.lost()

    def lost(self) -> NoReturn:
        """Яндекс токен не принимает: подключение ждет нового входа, и страница клиента по ссылке сразу дает кнопку."""
        with self.factory() as db:
            conn = connections.get(db, self.client_id)
            if conn is None or conn.status == "revoked":
                raise Stopped()
            if conn.status == "active" and not connections.mark_needs_action(db, conn, used=self.token_enc):
                raise Stopped()  # доступ тем временем дали заново: его проверит следующий проход
        self.ask_access("reconnect_yandex")
        raise AccessLost()

    def probe(self) -> None:
        """Главная страница сайта: свежая проба (общие пределы site_check) или недавний готовый результат."""
        if not site_check.try_acquire():
            self.soon = True
            return
        try:
            with self.factory() as db:
                claim = site_check.claim(db, self.client_id, self.host, self.url)
            if claim.kind == "run":
                try:
                    view = site_check.view_of(self.deps.probe(self.url), self.url)
                except Exception:  # noqa: BLE001 - проба не роняет проход: нет данных
                    view = site_check.view_of({"status": "unavailable", "reason": "Внутренняя ошибка пробы"}, self.url)
                with self.factory() as db:
                    site_check.store(db, self.client_id, claim.slot, view)
                self.view = view
            elif claim.kind == "cached":
                self.view = claim.view
            else:  # пробу только что делал кабинет: ее результат и берем
                with self.factory() as db:
                    view = site_check.last(db, self.client_id)
                if isinstance(view, dict) and host_of(view.get("url")) == self.host:
                    self.view = view
        finally:
            site_check.release()

    def account_known(self) -> bool:
        """Нет: ничего не выбираем и не добавляем, пока сотрудник не ответит, чей он. Список счетчиков читаем, только
        если на сайте работают счетчики, а не выбран ни один (их два, и который главный, решает человек): номер из
        списка, который стоит на сайте, доказывает связь."""
        with self.factory() as db:
            if not _unproven(db, self.conn, site_of(db, self.client_id), db.get(SiteSetup, self.site_id)):
                return True
        if self.view is None:
            self.soon = True  # сайт еще не прочитан: счетчик в его коде может доказать связь без вопроса
        elif (listed := self._listed_on_site()) is not False:
            self.soon = self.soon or listed is None
            return bool(listed)
        else:
            login = self._login()
            self.need("check_account", **({"account": login} if login else {}))
        return False

    def _listed_on_site(self) -> bool | None:
        """None: Метрика не ответила. Сначала повторяем сами, потом все же спрашиваем."""
        block = self._found("counters")
        running = frozenset(block.get("ids") or ()) - frozenset(block.get("inactive") or ())
        if self.counter is not None or not running:
            return False
        try:
            items = self.read(self.api.metrika_counters)
        except ApiError:
            return None if self.checks < SOON_CHECKS else False
        return any(str(c["id"]) in running and host_of(c["site"]) == self.host for c in items)

    def _login(self) -> str | None:
        """Логин аккаунта для вопроса сотруднику. Хранится в причинах, пока вопрос открыт. Не узнали: None."""
        try:
            return clean_text(self.deps.yandex()[0].user_info(self.token).login, 128) or None
        except y.OAuthError:
            return None

    def _found(self, block: str) -> dict:
        ok = self.view if isinstance(self.view, dict) and self.view.get("status") == "ok" else {}
        value = ok.get(block)
        return value if isinstance(value, dict) else {}

    def _page_read(self) -> bool:
        """Главная прочитана целиком и без менеджера тегов: какие счетчики на ней работают, видно."""
        page = self._found("counters")
        return page.get("status") in ("found", "not_in_html") and not page.get("unsure")

    def find_counter(self) -> None:
        with self.factory() as db:
            self.counter = db.scalar(select(Site.metrika_counter_id).where(Site.id == self.site_id))
        op = self.last_op("counter_create")
        if self.counter is not None and (op is None or op.status not in OPEN):
            return
        ids = frozenset(self._found("counters").get("ids") or ())
        running = ids - frozenset(self._found("counters").get("inactive") or ())
        worked: frozenset = frozenset()
        if op is not None and op.status in OPEN:  # до списка: он может не прочитаться, а страница уйти в кеш
            worked = self._remember(op, running)
        try:
            items = self.read(self.api.metrika_counters)
        except ApiError:
            return
        full = len(items) >= MAX_ITEMS  # список обрезан: «нет в списке» не значит «нет»
        fits = [c for c in items if resource_match.counter_fits(c, self.url, running)]
        # номер только в выключенной вставке, а счетчик заведен для другого адреса: сами не берем, спрашиваем человека
        asleep = [c for c in items if c not in fits and str(c["id"]) in ids]
        shared = False
        if _by_link(self.conn):  # доступ дан к одному домену: счетчики других сайтов клиента не берем и не показываем
            own = [c for c in fits if host_of(c["site"]) == self.host]
            shared, fits, asleep = bool(fits) and not own, own, []
        if op is not None and op.status in OPEN:
            unlisted = worked - {str(c["id"]) for c in items}
            if not self._settle_create(op, fits, ids, running, unlisted, full):
                return
            op = self.last_op("counter_create")  # исход записан: найденный счетчик берем уже в этом проходе
        if self.counter is not None:
            return
        made = self._created(op)
        if made is not None:
            return self.attach(made, next((c for c in items if c["id"] == made), None))
        free = self._free(fits)
        in_code = [c for c in free if str(c["id"]) in running]
        if len(free) > 1 and in_code and not resource_match.counter_fits(in_code[0], self.url):
            in_code = []  # на сайте работает счетчик другого адреса, а в аккаунте есть и свой: решает человек
        one = free[0] if len(free) == 1 else in_code[0] if len(in_code) == 1 else None
        if one is not None and full and str(one["id"]) not in running:  # второй подходящий мог остаться за пределом
            return self.need("choose_counter", reason="list_full", counters=_choices([one]))
        if one is not None:
            # счетчик другого адреса: что код работает, разбор страницы только предполагает, доказывают визиты отсюда
            if not resource_match.counter_fits(one, self.url) and (doubt := self._not_ours(one["id"])):
                return self.need("choose_counter", reason=doubt, counters=_choices([one]))
            # главную не прочитали целиком: на ней может работать другой счетчик этого же аккаунта, тогда решает человек
            if not self._page_read() and str(one["id"]) not in running and not _by_link(self.conn) and len(
                    self._free(items)) > 1:
                if self.view is None:
                    self.soon = True
                    return None
                if self._not_ours(one["id"]):
                    return self.need("choose_counter", reason="page_unread", counters=_choices([one]))
            return self.attach(one["id"], one)
        if free:
            return self.need("choose_counter", counters=_choices(free))
        if fits:
            return self.need("counter_in_other_project")
        if asleep and "counter_new" not in self.actions and (free := self._free(asleep)):
            return self.need("choose_counter", reason="inactive", counters=_choices(free))
        if full:
            return self.ask_access("create_counter", reason="list_full")
        self.create_counter(ids, shared)

    def _created(self, op: SiteSetupOp | None) -> int | None:
        """Счетчик, который мы уже создали, а проход оборвался до записи в сайт. Список Яндекса может его еще не
        показывать: берем номер из журнала, а не создаем второй. После нового нажатия и четверти часа список главнее:
        человек мог счетчик удалить."""
        if op is None or op.status != "done" or op.before.get("account") != self.account:
            return None
        fresh = op.created_at >= self.consent_at or now() - op.created_at < RECONCILE_AFTER
        return int(op.resource) if fresh else None

    def _free(self, fits: list) -> list:
        """Без счетчиков, которые уже ведут другой проект этого же человека (правило выбора в кабинете)."""
        with self.factory() as db:
            return self._free_in(db, fits)

    def _owner(self):
        """Чьи проекты сверяем: кто дал согласие, а если его уже нет, кто подключил Яндекс."""
        return self.user_id or self.conn.created_by

    def _free_in(self, db: Session, fits: list) -> list:
        owner = self._owner()
        user = db.get(AppUser, owner) if owner else None
        if user is None:
            return fits
        others = resource_match.other_projects(db, user, self.client_id)
        return [c for c in fits if resource_match.counter_holder(db, others, c) is None]

    def _remember(self, op: SiteSetupOp, running: frozenset) -> frozenset:
        """Номера, которые заработали на главной после начала создания, вместе с замеченными раньше: страница без них
        могла прийти из кеша."""
        noted = frozenset(op.after.get("appeared") or ())
        worked = noted | running - frozenset(op.before.get("seen") or ())
        if worked != noted:
            after = {"appeared": sorted(worked)}
            with self.factory() as db:
                db.execute(update(SiteSetupOp).where(SiteSetupOp.id == op.id, SiteSetupOp.status.in_(OPEN)).values(
                    after=SiteSetupOp.after.op("||")(cast(after, JSONB))))
                db.commit()
            op.after = {**op.after, **after}
        return worked

    def _settle_create(self, op: SiteSetupOp, fits: list, ids: frozenset, running: frozenset,
                       unlisted: frozenset, full: bool) -> bool:
        """Создание с неизвестным исходом решает только список счетчиков. True: операция закрыта. Мы создаем счетчик с
        адресом этого сайта: подошедший лишь по номеру в коде страницы создан не нами. Занятый другим проектом тоже.
        unlisted: новые номера, которые работали на главной, а в списке их нет."""
        if op.before.get("account") != _account_mark(self.conn):
            self.finish_op(op.id, "failed", error="account_changed")
            return True
        own = self._free([c for c in fits if resource_match.counter_fits(c, self.url)])
        # новые номера: до создания их на сайте не было, спящие тоже. Работавшие уже в журнале (`_remember`)
        appeared = frozenset(op.after.get("appeared") or ()) | ids - frozenset(op.before.get("seen") or ())
        read = self._page_read()  # иначе другого работающего номера могли не увидеть
        young = now() - op.created_at < RECONCILE_AFTER
        if len(own) == 1 and not full and read and appeared <= {str(own[0]["id"])}:
            # до создания подходящих не было (иначе бы не создавали), а теперь он один
            self.finish_op(op.id, "done", resource=str(own[0]["id"]))
            return True
        if own:
            return self._settle_unsure(op, own, self._free(fits), running, ask=read or not young)
        if full:
            self.need("counter_unknown")
            return False
        if young:
            self.soon = True
            return False
        asked = "counter_new" in self.actions and self.consent_at is not None and self.consent_at > op.created_at
        decided = self.counter is not None or asked
        if unlisted and not decided:
            # на сайте работал номер, которого в списке нет, и он мог быть нашим: другой счетчик сами не берем, пока
            # список его не покажет или человек не решит
            self.ask_access("foreign_counter", reason="created_unknown", ids=sorted(unlisted))
            return False
        self.finish_op(op.id, "failed", error="not_created")
        return True

    def _settle_unsure(self, op: SiteSetupOp, own: list, free: list, running: frozenset, ask: bool) -> bool:
        """Какой из счетчиков создали мы, по списку не видно, или на сайте тем временем заработал другой. Берем свой,
        который уже работает на сайте, иначе выбирает человек. До выбора операция остается с неизвестным исходом:
        второй счетчик не создаем. ask: пора спрашивать, а не ждать, пока прочитается главная."""
        in_code = [c for c in own if str(c["id"]) in running]
        if self.counter is None and len(in_code) == 1:
            self.attach(in_code[0]["id"], in_code[0])
            free = self._free(free)  # не записали: его успел занять другой проект, предлагать его нельзя
        if self.counter is None:
            if now() - op.created_at < RECONCILE_AFTER:  # список Яндекса мог еще не показать наш
                self.soon = True
            if ask and free:
                self.need("choose_counter", reason="created_unknown", counters=_choices(free))
            return False
        self.finish_op(op.id, "failed", error="not_identified")
        return True

    def create_counter(self, ids: frozenset, shared: bool = False) -> None:
        """Порядок причин: что на сайте, согласие владельца проекта, право в аккаунте Яндекса. Клиента по ссылке
        беспокоим последним, когда осталось только его разрешение. shared: в аккаунте клиента этот сайт уже считает
        счетчик другого его сайта; второй только отдельной кнопкой."""
        if "counter_new" not in self.actions:
            if shared:
                return self.ask_access("counter_shared")
            status = self._found("counters").get("status")
            if ids:
                return self.ask_access("foreign_counter", ids=sorted(ids))
            if self.view is None:
                self.soon = True
                return None
            if status == "not_determined":
                return self.ask_access("counter_maybe")
            if status != "not_in_html":
                return self.unread()
        if not y.write_enabled():
            return self.ask_access("create_counter", reason="manual")
        if "counter_create" not in self.actions:
            return self.ask_access("create_counter", reason="consent")
        if not self.may_create():
            return None
        with self.factory() as db:
            started = db.scalar(select(func.count()).select_from(SiteSetupOp).where(
                SiteSetupOp.site_id == self.site_id, SiteSetupOp.action == "counter_create",
                SiteSetupOp.created_at > func.now() - text("interval '1 day'")))
        last = self.last_op("counter_create")
        if (last is not None and last.status == "failed" and last.created_at >= self.consent_at
                and last.error != "rate_limited"
                and not (last.error in ("forbidden", "token_rejected") and last.after.get(RENEWED))):
            # отказ по существу: сам сервер не повторяет, повтор только новым нажатием (оно обновляет consent_at) или
            # после нового доступа к Яндексу (nudge)
            return self.ask_access("grant_counter_write" if last.error == "forbidden" else "counter_failed")
        if started >= CREATE_PER_DAY:
            return self.ask_access("counter_failed")
        self.guard("counter_create")
        op_id = self.open_op("counter_create", {"account": _account_mark(self.conn), "seen": sorted(ids)},
                             {"site": self.host})
        if op_id is None:
            return None
        try:
            counter = self.api.metrika_create_counter(self.token, self.url, self.host)
        except ApiError as e:
            if e.code in ("forbidden", "rejected", "rate_limited", "bad_url", "token_rejected"):  # точно не создан
                self.finish_op(op_id, "failed", error=e.code)
                if e.code == "token_rejected":
                    self.lost()
                if e.code != "rate_limited":
                    self.ask_access("grant_counter_write" if e.code == "forbidden" else "counter_failed")
            else:
                self.finish_op(op_id, "unknown", error=e.code)
                self.soon = True
            return None
        self.finish_op(op_id, "done", resource=str(counter))  # номер в журнале остается при любом сбое дальше
        return self.attach(counter)

    def attach(self, counter: int, item: dict | None = None) -> None:
        """Записать счетчик в сайт проекта, только если его там все еще нет, сайт тот же и счетчик не успел занять
        другой проект этого человека. item: счетчик из списка Яндекса; нет: его только что создали для этого сайта."""
        with self.factory() as db:
            if (owner := self._owner()) is not None:  # как в put_site: счетчики двух его проектов пишем по очереди
                db.execute(select(AppUser.id).where(AppUser.id == owner).with_for_update(key_share=True))
            _lock_people(db, self.client_id, self.user_id)
            site = self.lock_site(db)
            if site.metrika_counter_id is None:
                if not self._free_in(db, [item or {"id": counter, "site": self.url}]):  # заняли, пока ждали человека
                    db.rollback()
                    return self.need("counter_in_other_project")
                lead_goals.reset_on_counter_change(site, counter)
                site.metrika_counter_id, site.updated_at = counter, now()
                db.add(AuditLog(client_id=self.client_id, actor_user_id=self.user_id, actor_role="system",
                                action="site_setup.counter", detail={"counter": str(counter)}))
            self.counter = site.metrika_counter_id
            db.commit()
        self.progress = True
        self.deps.collect(self.client_id, ("metrika",))

    def webmaster(self) -> None:
        with self.factory() as db:
            site = site_of(db, self.client_id)
            if wm.host_matches(site):  # сайт Вебмастера у проекта уже есть: добавление с неизвестным исходом закрыто
                op = _last_op(db, self.site_id, self.host, "webmaster_add")
                if op is not None and op.status in OPEN:
                    _finish_op(db, op.id, OPEN, "done", resource=site.webmaster_host_id)
                    db.refresh(site)
            if site.wm_state == "VERIFIED" and wm.host_matches(site):
                self.wm_state = "VERIFIED"
                return
            if "webmaster:verify" not in self.conn.scopes.split():
                return self.ask_access("grant_webmaster")
            self.uin = site.wm_uin if wm.host_matches(site) else None
            self.wm_waiting = self.uin is None
            if not wm.allow_call(db, site):  # лимит частоты общий с кнопками Вебмастера
                self.soon = True
                return
            before = site.webmaster_host_id
            host_id = before if wm.host_matches(site) else None
        try:
            host_id = host_id or self._webmaster_host()
            if host_id is None:
                return
            result = self.read(self.api.webmaster_verification, host_id)
            if (result["state"] not in ("VERIFIED", "IN_PROGRESS") and result["uin"]
                    and self._found("verification").get("yandex") is True and "webmaster_add" in self.actions
                    and self.may_write()):
                self.guard("webmaster_add")  # код на главной: просим Яндекс проверить
                try:
                    result = self.api.webmaster_start_verification(self.token, host_id, "META_TAG")
                except ApiError as e:
                    if e.code != "already_in_progress":
                        raise
                    result = self.api.webmaster_verification(self.token, host_id)
        except ApiError as e:
            self._webmaster_error(e)
            return
        with self.factory() as db:
            if not wm.store(db, self.lock_site(db), self.url, before, host_id, result):
                raise Stopped()
        self.uin = result["uin"] if result["uin"] and UIN_RE.fullmatch(result["uin"]) else None
        self.wm_waiting, self.wm_state = self.uin is None, result["state"]
        if result["state"] == "VERIFIED":
            self.progress = True
            self.deps.collect(self.client_id, ("webmaster",))
        elif result["state"] == "IN_PROGRESS":
            self.soon = True
        elif "webmaster_add" not in self.actions:
            self.need("add_webmaster")  # подтверждение прав тоже запись в аккаунт: без согласия его делает человек
        elif result["state"] == "VERIFICATION_FAILED" and self._found("verification").get("yandex") is True:
            # метатег на главной есть, но Яндекс его не принял
            self.need("webmaster_other_code", **self._empty_tag())

    def _webmaster_error(self, e: ApiError) -> None:
        if e.code == "token_rejected":
            self.lost()
        elif e.code == "forbidden":
            self.ask_access("grant_webmaster")
        elif e.code == "hosts_limit":
            self.need("webmaster_limit")
        # остальное (сеть, лимит, непонятный ответ): следующий проход

    def _webmaster_host(self) -> str | None:
        """Сайт в Вебмастере аккаунта: подтвержденный, с тем же адресом, любой с этим именем; нет: добавить."""
        fits = [h for h in self.read(self.api.webmaster_hosts) if resource_match.webmaster_fits(h, self.url)]
        op = self.last_op("webmaster_add")
        if fits:
            best = min(fits, key=lambda h: (not h["verified"], wm.origin_of(h["host_id"]) != self.url.rstrip("/")))
            if op is not None and op.status in OPEN:
                self.finish_op(op.id, "done", resource=best["host_id"])
            return best["host_id"]
        if op is not None and op.status in OPEN:  # сайта в списке нет; повторное добавление у Яндекса безопасно
            self.finish_op(op.id, "failed", error="not_added")
        if "webmaster_add" not in self.actions:
            self.need("add_webmaster")
            return None
        if not self.may_write():
            return None
        self.guard("webmaster_add")
        op_id = self.open_op("webmaster_add", {}, {"site": self.host})
        if op_id is None:
            return None
        try:
            host_id = self.api.webmaster_add_host(self.token, self.url)["host_id"]
        except ApiError as e:
            certain = e.code in ("forbidden", "hosts_limit", "bad_url", "rate_limited", "token_rejected")
            self.finish_op(op_id, "failed" if certain else "unknown", error=e.code)
            raise
        self.finish_op(op_id, "done", resource=host_id)
        return host_id

    def data(self) -> None:
        """Визиты Метрики за последние дни. Число больше нуля: данные идут. Нет ответа и ноль различаются только здесь:
        ни то ни другое кабинет не выдает за «данные идут»."""
        if self.counter is None:
            return
        self.code_seen = (str(self.counter) in (self._found("counters").get("ids") or ())
                          and not self._inactive())
        today = now().astimezone(MSK).date()
        visits = None
        try:
            got = self.api.metrika_totals(self.token, self.counter, ["ym:s:visits"],
                                          today - timedelta(days=DATA_DAYS - 1), today)
            self.data_known, visits = True, got["values"][0] or 0
        except ApiError as e:
            if e.code == "token_rejected":  # отвергнут весь доступ или закрыт один счетчик: различает список
                before = self.token
                try:
                    self.read(self.api.metrika_counters)
                except ApiError:
                    self.soon = True
                    return
                if self.token != before:  # доступ обновили: счетчик проверит следующий проход
                    self.soon = True
                    return
            if e.code in ("token_rejected", "not_found"):  # счетчик выбран, но доступа к нему уже нет
                self.no_access = True
                self.need("counter_no_access")
                return
            self.soon = True
        if visits and self._maybe_preview():
            visits = 0
        try:  # чей счетчик и чьи визиты, смотрим каждый раз: адрес в Метрике могли сменить после выбора
            address = self._address()
            if visits:
                self.data_seen = address == "own" or self._visits_here(today)
        except ApiError:  # неизвестно: ни «данные идут», ни «данных нет», и номер никуда не несем
            self.soon, self.data_known = True, False
            return
        # код на главной чужого адреса не перевешивает: счетчик могли перенести, нужны визиты отсюда
        self.ours = (address in ("own", "shared") or self.code_seen and address != "foreign" or self.data_seen
                     or address == "new" and self._created_by_us())
        if not self.ours:
            self.stranger = "other_site" if address == "foreign" else "site_unknown"
            # ставить код не просим, он работает: сотрудник поправит адрес в Метрике или счетчик. Визиты не прочитали:
            # «посещений отсюда нет» не говорим
            if self.code_seen and self.data_known:
                self.need(OTHER_ADDRESS)

    def settings(self) -> None:
        """Учет чтения статей и цели-заявки настраивает сбор (`counter_reading`, `counter_goals`). Здесь только просим
        право, если оно нужно. Одно на обе настройки, поэтому просьба одна."""
        if not {READING, GOALS} & set(self.actions) or self.counter is None or not y.write_enabled():
            return
        with self.factory() as db:
            setup, conn = db.get(SiteSetup, self.site_id), connections.get(db, self.client_id)
            if setup is None or conn is None or not self.same_account(db):
                raise Stopped()
            site = db.get(Site, self.site_id)
            wanted = {READING: _reading_off(db, self.client_id, self.counter),
                      GOALS: site is not None and site.metrika_counter_id == self.counter and _lacks_goals(db, site)}
            lacks = [a for a, need in wanted.items()
                     if need and a in self.actions and not setting_granted(conn, setup, a)]
        if lacks:
            self.ask_access("grant_" + lacks[0])

    def _address(self) -> str:
        """Что счетчик считает по настройкам Метрики. own: только этот сайт; shared: и его, и другие адреса; foreign:
        другие; new: счетчика нет в списке и адреса в одиночном ответе нет (только что созданный); unknown: адрес стерли
        либо счетчика нет в обрезанном списке, а зеркал в одиночном ответе нет."""
        found = next((c for c in self.api.metrika_counters(self.token) if c["id"] == self.counter), None)
        mine = found or self.api.metrika_counter(self.token, self.counter)
        hosts = {host_of(s) for s in (mine["site"], *(mine.get("mirrors") or ())) if s}
        if self.host in hosts:
            return "own" if found and hosts == {self.host} else "shared"
        if found is None and not hosts:
            return "new"
        return "foreign" if found and hosts else "unknown"

    def _not_ours(self, counter: int) -> str | None:
        """Почему счетчик другого адреса нельзя взять самим; None: визиты этого сайта в нем есть. Метрика не ответила:
        «посещений нет» не говорим."""
        try:
            return None if self._visits_here(now().astimezone(MSK).date(), counter) else "other_address"
        except ApiError:
            self.soon = True
            return "metrika_silent"

    def _visits_here(self, today, counter: int | None = None) -> bool:
        """Есть ли среди визитов счетчика (по умолчанию выбранного) те, что начались на этом сайте."""
        got = self.api.metrika_table(self.token, counter or self.counter, ["ym:s:startURLDomain"], ["ym:s:visits"],
                                     today - timedelta(days=DATA_DAYS - 1), today, limit=DOMAINS_MAX, sort="visits")
        if any(host_of(r["dims"][0]["name"] or r["dims"][0]["id"]) == self.host and (r["values"][0] or 0) > 0
               for r in got["rows"]):
            return True
        if got["total_rows"] > len(got["rows"]):  # адресов больше, чем прочитали: нашего могли не увидеть
            raise ApiError("bad_response")
        return False

    def _inactive(self) -> bool:
        """Номер нашего счетчика есть в коде, но только там, где браузер его не выполняет (ждет согласия посетителя или
        выключен). Установкой это не считаем и второй счетчик сами не ставим."""
        return str(self.counter) in (self._found("counters").get("inactive") or ())

    def _ask_tag(self, missing: dict) -> None:
        """Сами метатег не поставили, а на странице его точно нет (None: прочитана не вся): просим поставить руками,
        даже если про счетчик еще сомневаемся (он может стоять в тег-менеджере)."""
        if "yandex_verification" in missing and self._found("verification").get("yandex") is False:
            for need in self.needs:
                if need["code"] == "install_code":
                    need.update({"tag": True, **self._empty_tag()})

    def _empty_tag(self) -> dict:
        """На главной есть yandex-verification без кода: вместо второго тега просим заполнить или убрать этот."""
        empty = isinstance(self.view, dict) and self.view.get("yandex_tag_empty")
        return {"empty_tag": True} if empty else {}

    def _maybe_preview(self) -> bool:
        """Визиты мог дать предпросмотр нашего запроса (Vercel, Netlify, ветка на компьютере владельца): счетчик в нем
        работает, а на сайте его еще нет. Пока счетчика не видно на главной, такие визиты установку не доказывают.
        Запрос принят и номер на главной есть, пусть и в невыполняемой вставке: это уже не предпросмотр."""
        on_page = str(self.counter) in (self._found("counters").get("ids") or ())
        if self.code_seen:
            return False
        with self.factory() as db:
            rows = db.scalars(select(SiteSetupOp).where(
                SiteSetupOp.site_id == self.site_id, SiteSetupOp.host == self.host,
                SiteSetupOp.action == "install_repo")).all()
            old = now() - timedelta(days=DATA_DAYS)  # закрытый (и со слов человека) запрос визитов больше не дает
            return any(site_template.has_value(op.after["code"], "metrika_id", str(self.counter))
                       and not (on_page and op.after.get("merged"))
                       and not (op.updated_at <= old and (op.status in ("failed", "rolled_back")
                                                          or op.after.get("closed_by_person"))) for op in rows)

    # --- код на сайте ---

    def install(self) -> None:
        self.install_blog()
        missing = {}
        wp, pr = self.last_op("install_wordpress"), self.last_op("install_repo")
        open_wp = wp is not None and wp.status in OPEN
        open_repo = pr is not None and (pr.status in OPEN or pr.status == "done" and not pr.after.get("merged"))
        found = self._found("counters").get("status")
        if self.view is None or found in (None, "no_data"):  # что стоит на сайте, неизвестно: вслепую не ставим
            if self.view is not None:
                self.unread()
            self.unsettled = open_repo
            return
        blind = False
        if self.counter is not None and not self.no_access and not self.code_seen and not self.data_seen:
            unsure = self._found("counters").get("unsure") or ("manager" if found == "not_determined" else None)
            if self.stranger:
                self.need("install_code", reason=self.stranger)
            elif self._inactive():
                self.need("install_code", reason="inactive")  # вставка уже есть: ни плагином, ни запросом не дублируем
            elif unsure == "number" and not self._created_by_us():  # номер не прочитан: может быть, наш
                self.need("install_code", reason="unread")
            elif unsure and not self._created_by_us():  # может стоять там, куда проба не дошла: второй раз не ставим
                self.need("install_code", reason="truncated" if unsure == "truncated" else "not_determined")
            elif not self.data_known:
                blind = True  # Метрика не ответила: код мог стоять там, где его не видно, поэтому вслепую не ставим
            elif self.hidden:
                self.need("install_code", reason="hidden")
            else:
                missing["metrika_id"], self.lacking = str(self.counter), True
        if self.uin and self.wm_state != "VERIFIED" and self._found("verification").get("yandex") is not True:
            missing["yandex_verification"] = self.uin
        if blind and (missing or self.checks >= HIDDEN_AFTER):  # разовый сбой без другой работы человеку не показываем
            self.need("install_code", reason="metrika_silent")
        if (blind or self.no_access or self.stranger == "site_unknown") and open_repo:
            self.unsettled = True  # нужен ли еще наш запрос, решим, когда счетчик снова ответит
            return
        # запись с неизвестным исходом дочитываем, даже если код уже виден и ставить нечего; непринятый запрос тоже:
        # ненужный нужно закрыть, иначе его позднее принятие поставит второй счетчик
        if not missing and not open_wp and not open_repo:
            return
        with self.factory() as db:
            channel = channel_of(db, self.client_id, site_of(db, self.client_id), self.view)
        # репозиторий отключили в кабинете, а наш запрос в нем открыт: просим вернуть доступ, а не ставить второй код
        cut_off = channel in ("static", "other") and _unsettled_pull(pr) is not None
        if channel == "wordpress" and "install_wordpress" in self.actions and (missing or open_wp):
            self.install_wordpress(missing)
            if any(n["code"] in PLUGIN_STOPS for n in self.needs):
                self._ask_tag(missing)
        elif (channel == "repo" or cut_off) and "install_repo" in self.actions and (missing or open_repo):
            self.install_repo(missing)
            open_repo = False
        elif missing and channel == "wordpress" and (step := self._wordpress_step()) is not None:
            self.need(step, **({"connected": False} if step == "install_plugin" else {}))
        elif missing:
            self.need("install_code")
            self._ask_tag(missing)
        # код теперь ставится другим путем (сайт перенесли на Тильду или WordPress либо настройку запустили снова без
        # запроса в репозиторий): прежний запрос никто не ждет, а его позднее принятие дало бы второй счетчик
        if open_repo:
            self.install_repo({}, leave=True)
            self.needs.sort(key=lambda n: n["code"] != "close_repo_pr")  # сначала закрыть запрос, потом ставить код

    def _created_by_us(self) -> bool:
        op = self.last_op("counter_create")
        return op is not None and op.status == "done" and op.resource == str(self.counter)

    def install_blog(self) -> None:
        """Блог на нашем поддомене: номер счетчика в настройках блога, на страницы попадает с доставкой. Без согласия
        только говорим, что в блоге остался прежний наш номер: пустой блог карточка предлагает сама (`_offer`)."""
        if self.counter is None or not self.ours:
            return
        broken = self.last_op("install_blog")
        if broken is not None and broken.status in OPEN:  # проход оборвался на записи: что вышло, видно по самому блогу
            with self.factory() as db:
                row = blog.get(db, self.client_id)
                done = row is not None and str(row.metrika_id) == broken.after.get("metrika_id")
            self.finish_op(broken.id, "done" if done else "failed", error=None if done else "not_applied")
        with self.factory() as db:
            row = _open_blog(db, self.client_id)
            if row is None or row.metrika_id == self.counter:
                return
            old = row.metrika_id
            # другой номер меняем, только если поставили его сами: номер, который вписал человек, остается
            if old is not None and not _put_by_us(db, self.site_id, self.host, old):
                return
        if "install_blog" not in self.actions:
            if old is not None:
                self.need(BLOG_LAG)
            return
        self.guard("install_blog")
        op_id = self.open_op("install_blog", {"metrika_id": str(old or "")}, {"metrika_id": str(self.counter)})
        if op_id is None:
            return
        with self.factory() as db:
            done = _set_blog(db, self.client_id, old, self.counter)
        self.finish_op(op_id, "done" if done else "failed", error=None if done else "changed_since")

    def _hidden(self, missing: dict) -> None:
        """Код поставлен, а на главной его не видно."""
        if missing and self.checks >= HIDDEN_AFTER:
            self.need("code_not_visible")

    def _wordpress_step(self) -> str | None:
        """Доступа к WordPress нет: чего ждем от клиента до согласия передать номера плагину. Вставлять код руками рано.
        Начатое и отключенное подключение это строка revoked, а не доступ. None: доступ есть."""
        with self.factory() as db:
            row = wp_credentials.get(db, self.client_id)
        if row is None or row.status == "revoked":
            return "install_plugin"
        return "reconnect_wordpress" if row.status == "needs_action" else None

    def install_wordpress(self, missing: dict) -> None:
        with self.factory() as db:
            row = wp_credentials.get(db, self.client_id)
            if row is not None and row.status == "needs_action":  # доступ был и пропал: возвращает его клиент
                return self.need("reconnect_wordpress")
            used = row.app_password_enc if row is not None else None
            try:
                loaded = wp_credentials.load(db, self.client_id)
            except crypto.KeyUnavailable:
                raise
            except crypto.CryptoError:
                return self.need("reconnect_wordpress")
        if loaded is None:
            return self.need("install_plugin", connected=False)
        try:
            adapter = self.deps.wordpress(loaded[0])
        except ValueError:
            return self.need("reconnect_wordpress")
        with adapter:
            try:
                state = adapter.connect_state()
            except EditError as e:
                if e.code == "auth" and used is not None and self._wordpress_lost(adapter, used):
                    return self.need("reconnect_wordpress")
                code = {"not_found": "install_plugin", "forbidden": "allow_plugin"}.get(e.code)
                if code == "install_plugin":
                    self.need(code, connected=True)
                elif code:
                    self.need(code)
                elif self.checks >= HIDDEN_AFTER:  # не разовый сбой сети: сайт раз за разом отвечает не то
                    self.need("plugin_blocked")
                return None  # сеть, лимит, 5xx: следующий проход
            have = state["values"]
            op = self.last_op("install_wordpress")
            if op is not None and op.status in OPEN:
                self._settle_plugin(op, have)
                op = self.last_op("install_wordpress")
            ours = op.after if op is not None and op.status == "done" else {}
            if any(have[k] not in ("", v, ours.get(k)) for k, v in missing.items()):
                return self.need("plugin_other_values")
            want = {**have, **missing}
            if want == have:
                return self._hidden(missing)
            if not state["can_write"]:
                return self.need("allow_plugin")
            if self._refused("install_wordpress") >= REFUSALS:  # читать дают, писать нет: защита сайта или хостинга
                return self.need("plugin_blocked")
            self.guard("install_wordpress")
            op_id = self.open_op("install_wordpress", have, want)
            if op_id is None:
                return None
            try:
                got = adapter.connect_write(have, want)
            except EditError as e:
                self.finish_op(op_id, "unknown" if e.sent else "failed", error=e.code)
                self.soon = True
                return None
            if got["values"] != want:
                self.finish_op(op_id, "unknown", error="mismatch")
                self.soon = True
                return None
            return self.finish_op(op_id, "done")

    def _wordpress_lost(self, adapter, used: bytes) -> bool:
        """Плагин ответил 401. Доступ потерян, только если сам WordPress тоже не узнал пароль: тогда это видят кабинет,
        публикатор и ссылка клиента. Сбой сети, 401 не от WordPress (хостинг закрыл сайт своим паролем), защита одного
        адреса или доступ, который тем временем вернули: False."""
        report = adapter.check_access()
        if report.problem not in wp_credentials.LOST or not report.code:
            return False
        with self.factory() as db:
            return wp_credentials.mark_lost(db, self.client_id, used, report.problem)

    def _settle_plugin(self, op: SiteSetupOp, have: dict) -> None:
        """Запись с неизвестным исходом решает чтение. Повтор безопасен: плагин сам сверяет прежние значения."""
        if _has(have, op.after, op):
            self.finish_op(op.id, "done")
        else:
            self.finish_op(op.id, "failed", error="not_applied" if _has(have, op.before, op) else "changed_since")

    def _refused(self, action: str) -> int:
        """Сколько записей этого вида не удалось за сутки. Новое нажатие человека начинает счет заново."""
        with self.factory() as db:
            return db.scalar(select(func.count()).select_from(SiteSetupOp).where(
                SiteSetupOp.site_id == self.site_id, SiteSetupOp.host == self.host, SiteSetupOp.action == action,
                SiteSetupOp.status == "failed", SiteSetupOp.created_at >= self.consent_at,
                SiteSetupOp.created_at > func.now() - text("interval '1 day'")))

    def install_repo(self, missing: dict, leave: bool = False) -> None:
        """leave: репозиторий больше не путь на сайт, свой непринятый запрос закрываем. Нового не открываем."""
        try:
            repo, name = _open_repo(self.factory, self.deps, self.client_id)
        except site_template.TemplateError as e:
            self.unsettled = e.code in ("unavailable", "rate_limited")  # судьбу запроса узнаем в следующий проход
            return self._lost_repo(missing, leave) if e.code == "no_access" else None
        try:
            self._install_repo(repo, name, missing, leave)
        except site_template.TemplateError as e:
            op = self.last_op("install_repo")
            if e.code == "token_invalid" or e.code == "forbidden" and op is not None and not _readable(repo, op):
                return self._lost_repo(missing, leave)  # в кабинете доступ числится рабочим, а GitHub его уже не принял
            self.unsettled = op is not None and op.status in OPEN and e.code in ("unavailable", "rate_limited")
            if not missing and op is not None and op.status == "done" and op.resource:
                # ставить нечего, а закрыть ненужный запрос не вышло: «готово» с ним не пишем, просим человека
                self.need("close_repo_pr", number=int(op.resource), url=_pull_url(name, int(op.resource)))
            elif missing and e.code not in ("unavailable", "rate_limited"):
                self.need("install_code", reason=e.code)
                if e.code not in ("in_template", "template_has_block"):  # там метатег уже может лежать
                    self._ask_tag(missing)
        finally:
            repo.close()
        return None

    def _lost_repo(self, missing: dict, leave: bool) -> None:
        """Доступа к репозиторию нет: что стало с нашим запросом, не видно, поэтому даем человеку ссылку на него. Лишний
        просим закрыть и ждем его слова (check_now, closed): иначе позднее принятие дало бы второй счетчик."""
        op = self.last_op("install_repo")
        pull, needless = {}, False
        number = _unsettled_pull(op)
        if op is not None and number is not None:
            pull = {"number": number, "url": _pull_url(op.after["repo"], number)}
            needless = leave or self._outdated(op, missing)
        if missing:  # с доступом ненужный запрос закроем сами
            self.need("reconnect_repo", **pull, **({"outdated": True} if needless else {}))
        elif needless:
            self.need("close_repo_pr", **pull, lost=True)

    def _install_repo(self, repo, name: str, missing: dict, leave: bool = False) -> None:
        op, old = self.last_op("install_repo"), ""
        if op is not None and op.after.get("repo") != name:  # репозиторий в кабинете сменили: прежняя запись не о нем
            if op.status in OPEN:
                self.finish_op(op.id, "failed", error="repo_changed")
            op = None
        if op is not None and op.status in OPEN and (not missing or self._outdated(op, missing)):
            pull = repo.pull(op.id.hex)  # не досылаем уже ненужное, только узнаем судьбу запроса
            if pull is None:
                self.finish_op(op.id, "failed", error="outdated" if missing else "not_applied")
            else:
                self.finish_op(op.id, "done", resource=str(pull.number))
            op = self.last_op_by_id(op.id)
        if op is not None and op.status == "done":
            pull = repo.pull(op.id.hex)
            state = "closed" if pull is None else pull.state
            if state == "open" and op.after.get("closed_by_person"):  # запрос открыт: прежнее слово больше не действует
                after = {k: v for k, v in op.after.items() if k != "closed_by_person"}
                with self.factory() as db:
                    _finish_op(db, op.id, ("done",), "done", error=op.error, after=after)
                op = self.last_op_by_id(op.id)
            needless = state == "open" and (leave or self._outdated(op, missing))
            if (state == "closed" and op.error == "outdated") or needless:
                op, state = self._withdraw(repo, op, pull if state == "open" else None, leave)
            if state == "closed" and op.status == "done":
                with self.factory() as db:
                    _finish_op(db, op.id, ("done",), "failed", error="pr_closed")
                if missing:
                    self.need("install_code", reason="pr_closed")
                    self._ask_tag(missing)
                return None
            if state == "open":
                if missing:
                    self._ask_approval(name, pull.number, op)
                return None
            if state == "merged":
                if not op.after.get("merged"):  # дальше запрос перечитываем, только когда на сайте чего-то не хватает
                    with self.factory() as db:
                        _finish_op(db, op.id, ("done",), "done", after={**op.after, "merged": True})
                old = op.after["code"]
                if all(site_template.has_value(old, k, v) for k, v in missing.items()):
                    return self._hidden(missing)
                # принятая вставка без нужного сейчас значения (сменили счетчик, код Вебмастера пришел позже): кэш ни
                # при чем, предлагаем заменить ее целиком
        if not missing:
            return None
        if (op is not None and op.status == "failed" and op.error not in ("outdated", "in_template")
                and op.created_at >= self.consent_at):
            self.need("install_code", reason=op.error)
            if op.error != "template_has_block":
                self._ask_tag(missing)
            return None
        if op is not None and op.status in ("failed", "rolled_back"):  # замена не состоялась: прежняя вставка на месте
            old = op.before.get("code", "")
        if op is None or op.status not in OPEN:
            if self.counter is None or self.wm_waiting:
                return None  # один запрос со всем кодом сразу, а не два подряд
            template = repo.find_template(repo.base())
            values = dict(missing)
            if old:  # в новой вставке остается то наше, что нужно и сейчас: без метатега Яндекс снимет подтверждение.
                # Счетчика в прежней не было: он стоит на сайте сам, второй раз не ставим
                values.setdefault("yandex_verification", self.uin or self._stored_uin(old))
                if site_template.has_value(old, "metrika_id", str(self.counter)):
                    values["metrika_id"] = str(self.counter)
            code = site_template.block(values.get("metrika_id", ""), values.get("yandex_verification", ""),
                                       template.path)
            before = {"code": old} if old else {}
            _change(before)(template.text, code)  # проверка до записи в журнал
            self.guard("install_repo")
            op_id = self.open_op("install_repo", before, {"path": template.path, "code": code, "repo": name})
            if op_id is None:
                return None
            op = self.last_op_by_id(op_id)
        else:
            self.guard("install_repo")
        try:
            pull = _propose(repo, op.id.hex, op.after["path"], op.after["code"], _change(op.before),
                            *_pr_words(op.after["code"], op.before.get("code", "")))
        except site_template.TemplateError as e:
            # ветка и запрос ищутся по метке операции: повтор после обрыва второго запроса не создаст
            temporary = e.sent or e.code in ("unavailable", "rate_limited")
            self.finish_op(op.id, "unknown" if temporary else "failed", error=e.code)
            raise
        self.finish_op(op.id, "done", resource=str(pull.number))
        self._ask_approval(name, pull.number, op)
        return None

    def _ask_approval(self, name: str, number: int, op: SiteSetupOp) -> None:
        self.need("approve_repo_pr", number=number, url=_pull_url(name, number),
                  adds=site_template.contents(op.after["code"], op.before.get("code", "")),
                  drops=site_template.dropped_counter(op.after["code"], op.before.get("code", "")))

    def _outdated(self, op: SiteSetupOp, missing: dict) -> bool:
        """Запрос еще не принят, а нужно уже другое: нет нужного значения или в нем лишний счетчик (прежний либо тот,
        что уже стоит на сайте сам). Просить принять такой запрос нельзя."""
        if not missing and self.wm_state == "VERIFIED":
            return True  # ставить больше нечего
        code, old, counter = op.after["code"], op.before.get("code", ""), str(self.counter)
        if not all(site_template.has_value(code, k, v) for k, v in missing.items()):
            return True
        kept = "metrika_id" in missing or site_template.has_value(old, "metrika_id", counter)
        return site_template.has_counter(code) and not (kept and site_template.has_value(code, "metrika_id", counter))

    def _withdraw(self, repo, op: SiteSetupOp, pull, leave: bool = False) -> tuple[SiteSetupOp, str]:
        """Закрыть свой устаревший запрос. Отметка в журнале до вызова: ответ потерян или проход оборвался, следующий
        увидит, что запрос закрыли мы, а не человек. Возвращает запись и судьбу запроса: merged, если его успели
        принять, пока мы закрывали."""
        if pull is not None:
            self.guard(None if leave else "install_repo")  # новое согласие для другого пути репозитория уже не содержит
            with self.factory() as db:
                _finish_op(db, op.id, ("done",), "done", error="outdated")
            repo.close_pull(pull, op.id.hex)
            pull = repo.pull(op.id.hex)
        if pull is not None and pull.state == "merged":
            return self.last_op_by_id(op.id), "merged"
        with self.factory() as db:
            _finish_op(db, op.id, ("done",), "failed", error="outdated")
        return self.last_op_by_id(op.id), "closed"

    def _stored_uin(self, code: str) -> str:
        """Код Вебмастера этого сайта, если он уже стоит в нашей вставке."""
        with self.factory() as db:
            uin = values_of(site_of(db, self.client_id))["verification_code"]
        return uin if uin and site_template.has_value(code, "yandex_verification", uin) else ""

    def last_op_by_id(self, op_id) -> SiteSetupOp:
        with self.factory() as db:
            op = db.get(SiteSetupOp, op_id)
            db.expunge(op)
            return op

    # --- итог ---

    def finish(self) -> None:
        """Записать итог прохода, если аренда наша и согласие не отозвали (иначе только отпустить аренду). Пока шел
        проход, счетчик, аккаунт Яндекса или согласие могли смениться: ответы о прежнем к новому не относятся.
        Смена счетчика и аккаунта заканчивается на строке настройки (nudge), ее блокировки здесь достаточно."""
        moment, fresh = now(), False
        with self.factory() as db:
            row = db.scalar(select(SiteSetup).where(
                SiteSetup.site_id == self.site_id, SiteSetup.lease_token == self.lease).with_for_update())
            if row is None:
                db.rollback()
                return
            # чтение до первого изменения row: вторая запись той же строки в транзакции заново проверяет внешний ключ и
            # ждет строку сайта, а put_site и ссылка держат ее и ждут нас (приемка 1322)
            counter = db.scalar(select(Site.metrika_counter_id).where(Site.id == self.site_id))
            same = (row.consent_at == self.consent_at and frozenset(row.consent_actions) == self.actions
                    and counter == self.counter and self.same_account(db))
            row.lease_token = row.lease_until = None
            if row.status == "active" and row.host == self.host:
                row.checked_at = row.updated_at = moment
                if same:
                    if self.code_seen and row.code_seen_at is None:
                        row.code_seen_at, self.progress = moment, True
                    elif (not self.code_seen and self.data_known and not self.data_seen and row.code_seen_at
                          and (self.lacking or self._found("counters").get("status") in ("found", "not_in_html")
                               and not self._found("counters").get("unsure"))):
                        # код с главной убрали или выключили, и визитов нет: прежние отметки к сайту больше не относятся
                        row.code_seen_at = row.data_seen_at = None
                    if self.data_seen:
                        if row.data_seen_at is None:
                            self.progress = fresh = True
                        row.data_seen_at = moment  # равно checked_at: визиты есть и в последней проверке
                    row.needs = self.needs
                if not same or row.next_at != self.next_at:  # nudge во время прохода: его повода проход не видел
                    row.next_at = moment
                elif (self.data_seen and self.wm_state == "VERIFIED" and not self.needs
                      and not self.unsettled):
                    row.status, row.next_at, row.checks = "done", None, 0
                else:
                    row.checks = 0 if self.progress else row.checks + 1
                    usual = DELAYS[min(row.checks, len(DELAYS) - 1)]
                    delay = SOON if self.soon and row.checks <= SOON_CHECKS else usual
                    row.next_at = moment + timedelta(seconds=delay)
            db.commit()
        if fresh:
            self.deps.collect(self.client_id, ("metrika",))

    def release(self) -> None:
        with self.factory() as db:
            db.execute(update(SiteSetup).where(
                SiteSetup.site_id == self.site_id, SiteSetup.lease_token == self.lease, SiteSetup.status == "active",
                SiteSetup.next_at.is_not_distinct_from(self.next_at))  # nudge во время прохода не отодвигаем
                .values(next_at=func.now() + _seconds(timedelta(seconds=DELAYS[1]))))
            _drop_lease(db, self.site_id, self.lease)


PR_BODY = ("Меняется один файл, вставка стоит между метками `echo-ai-setup:start` и `echo-ai-setup:end`. На сайт она "
           "попадет, только когда вы примете этот запрос. Отменить ее можно в кабинете Echo AI.\n")
UNDO_BODY = ("Отмена в кабинете Echo AI: из шаблона убирается вставка между метками `echo-ai-setup:start` и "
             "`echo-ai-setup:end`.\n")


def _title(adds: list[str]) -> str:
    return " и ".join({"counter": "счетчик Метрики", "tag": "код подтверждения"}[k] for k in adds)


def _pr_words(code: str, old: str) -> tuple[str, str]:
    """Заголовок и описание запроса по тому, что в нем есть: про второй счетчик принимающий гадать не должен."""
    adds, gone = site_template.contents(code, old), site_template.dropped_counter(code, old)
    drops = "Прежний счетчик Метрики № %s этот запрос убирает.\n\n" % gone if gone else ""
    if not adds:
        return ("Echo AI: обновить код на сайте",
                "Echo AI предлагает обновить свою вставку в шаблоне сайта.\n\n" + drops + PR_BODY)
    what = " и ".join({"counter": "код Яндекс Метрики", "tag": "метатег подтверждения прав в Яндекс Вебмастере"}[k]
                      for k in adds)
    text = "Echo AI предлагает добавить в шаблон сайта %s.\n\n" % what
    if adds == ["tag"] and not gone:
        text += "Счетчик Метрики этот запрос не добавляет и не меняет.\n\n"
    return "Echo AI: " + _title(adds), text + drops + PR_BODY


def _change(before: dict):
    """Как менять шаблон: первая вставка или замена прежней нашей (before["code"])."""
    old = before.get("code")
    return (lambda text, code: site_template.replace(text, old, code)) if old else site_template.insert


def _has(have: dict, want: dict, op: SiteSetupOp) -> bool:
    """Стоят ли в плагине значения want. Смотрим только те, что меняла операция: остальные мог вписать человек."""
    return all(have[k] == want[k] for k in want if op.before[k] != op.after[k])


def _unsettled_pull(op: SiteSetupOp | None) -> int | None:
    """Номер отправленного запроса, о судьбе которого мы не знаем ни от GitHub, ни со слов человека."""
    if op is None or op.status != "done" or not op.resource:
        return None
    if op.after.get("merged") or op.after.get("closed_by_person"):
        return None
    return int(op.resource)


def _readable(repo, op: SiteSetupOp) -> bool:
    """Отказали в одной записи или во всем: в первом случае судьбу запроса мы увидим сами."""
    try:
        repo.pull(op.id.hex)
    except site_template.TemplateError as e:
        return e.code not in ("token_invalid", "forbidden")
    return True


def _pull_url(repo: str, number: int) -> str:
    return "https://github.com/%s/pull/%d" % (repo, number)


def _propose(repo, mark: str, path: str, code: str, change, title: str, body: str) -> site_template.Pull:
    """Запрос с нынешним текстом шаблона из ветки по умолчанию. Уже отправлен: вернуть его."""
    found = repo.pull(mark)
    if found is not None:
        return found
    base = repo.base()
    template = repo.find_template(base)
    if template.path != path:
        raise site_template.TemplateError("template_unclear")
    return repo.propose(mark, base, path, change(template.text, code), title, body)


def _open_repo(factory, deps, client_id):
    """(TemplateRepo, имя репозитория) по действующему доступу клиента. TemplateError no_access или unavailable."""
    with factory() as db:
        row = repo_access.get(db, client_id)
        if row is None or row.status != "active":
            raise site_template.TemplateError("no_access")
        try:
            token = repo_access.token_for(row, write=True, gateway=deps.github_app())
        except crypto.KeyUnavailable:
            raise
        except crypto.CryptoError:
            raise site_template.TemplateError("no_access") from None
        except app_gh.AppError as e:
            raise site_template.TemplateError("no_access" if e.permanent else "unavailable") from None
        return deps.repo(token, row.repo), row.repo


def _set_blog(db: Session, client_id, expected: int | None, value: int | None) -> bool:
    row = blog.get(db, client_id)
    if row is None:
        return False
    db.refresh(row, with_for_update=True)
    if row.metrika_id != expected:
        db.rollback()
        return False
    row.metrika_id = value
    db.commit()
    return True


def channel_of(db: Session, client_id, site: Site | None, view: dict | None) -> str:
    """Как код попадает на основной сайт: wordpress (плагин), repo (запрос в GitHub) или движок с ручной установкой."""
    engine = site.engine if site is not None else "unknown"
    if engine == "unknown" and isinstance(view, dict) and view.get("engine"):
        engine = view["engine"]
    if engine == "wordpress":
        return "wordpress"
    row = repo_access.get(db, client_id)
    if engine not in ("tilda", "bitrix") and row is not None and row.status == "active":
        return "repo"
    return engine if engine in ("tilda", "bitrix", "static") else "other"


def run(client_id, deps=None) -> str:
    """Один проход настройки сайта клиента. Возвращает короткий итог для журнала службы. Не бросает."""
    deps = deps or _deps
    try:
        current = _begin(client_id, deps)
    except Exception as e:  # noqa: BLE001
        log.error("настройка сайта клиента %s: проход не начат (%s)", client_id, type(e).__name__)
        passes.failed(e)
        return "error"
    if current is None:
        return "skipped"
    try:
        current.work()
        current.finish()
        if current.refused:
            passes.failed(ApiError("unavailable"))
        else:
            passes.fine()
        return "ok"
    except Stopped:
        current.release()
        return "stopped"
    except Exception as e:  # noqa: BLE001 - один клиент не роняет остальных; незаконченная запись станет unknown
        passes.failed(e)
        current.release()
        log.error("настройка сайта клиента %s: ошибка %s", client_id, type(e).__name__)
        return "error"
    finally:
        if current.api is not None:
            getattr(current.api, "forget_tokens", lambda: None)()


def forget_login(setup: SiteSetup | None) -> None:
    """Логин аккаунта (`Pass._login`) нужен, только пока вопрос открыт и настройка идет. Без commit."""
    if setup is not None:
        setup.needs = [{k: v for k, v in n.items() if k != "account"} for n in setup.needs or ()]


def _begin(client_id, deps) -> Pass | None:
    with deps.factory()() as db:
        site, setup = site_of(db, client_id), setup_of(db, client_id)
        if site is None or setup is None or setup.status != "active":
            return None
        if setup.host != host_of(site.url):  # адрес сменили мимо кабинета: согласие было для другого сайта
            _switch_off(setup)
            db.commit()
            return None
        if service_hold.is_held(db, client_id):
            setup.next_at = now() + HELD_DELAY
            forget_login(setup)
            db.commit()
            return None
        if restore_guard.outbound_block(db) is not None:  # сделанное после копии в базе не видно: второй раз не делаем
            setup.next_at = now() + RESTORE_DELAY
            db.commit()
            return None
        if setup.deadline_at is not None and setup.deadline_at <= now():
            setup.status, setup.next_at = "expired", None
            forget_login(setup)
            db.commit()
            return None
        lease = _take_lease(db, site.id)
        if lease is None:
            return None
        db.refresh(site)
        db.refresh(setup)
        return Pass(deps, client_id, site, setup, lease)


def submit(client_id, runner=None, deps=None) -> None:
    """Поставить проход в поток. Уже ждет в этом процессе: не дублируется. Не бросает: досмотрит обход по расписанию."""
    with _queue_lock:
        if client_id in _queued:
            return
        _queued.add(client_id)

    def job():
        with _queue_lock:
            _queued.discard(client_id)
        run(client_id, deps)

    try:
        (runner or _runner).submit(job)
    except Exception:  # noqa: BLE001 - служба останавливается
        with _queue_lock:
            _queued.discard(client_id)
        log.warning("настройка сайта клиента %s не поставлена (%s)", client_id, type(sys.exc_info()[1]).__name__)


# ---------- действия человека ----------

def start(db: Session, client_id, *, user_id, actions, version: str, source: str = "owner",
          with_link: bool = False) -> SiteSetup | None:
    """Согласие на список действий для текущего сайта и запуск. Повторное нажатие заменяет список и срок.
    source link: согласие дал владелец сайта по персональной ссылке (вызывает обработчик ссылки).
    account_checked относится к подключенному сейчас аккаунту и держится, пока аккаунт и сайт те же.
    with_link: вместе с выпуском ссылки (решение 1322). Только из состояния «не запущена», иначе None: у идущей свое
    согласие. Фиксирует транзакцию вызвавший: отказ в ссылке не оставляет запущенную настройку."""
    if version != CONSENT_VERSION:
        raise Refused("consent_outdated")
    chosen = set(actions)
    if not chosen <= set(CONSENT):
        raise Refused("bad_action", 422)
    if source == "link":  # без согласия сотрудника: ни счетчика (решение 1284, п. 3), ни кода на сайт
        chosen &= LINK_ACTIONS
    if "counter_new" in chosen:
        chosen.add("counter_create")
    # порядок блокировок: человек, клиент, подключение, сайт (_lock_people); клиент целиком, как у сохранения сайта
    _lock_people(db, None, user_id)
    db.execute(select(Client.id).where(Client.id == client_id).with_for_update())
    if source == "owner" and db.scalar(select(Membership.user_id).where(
            Membership.user_id == user_id, Membership.client_id == client_id, Membership.role == "owner")) is None:
        db.rollback()  # пока нажатие ждало блокировку, проект передали другому: согласие уже не его
        raise Refused("owner_only", 403)
    conn = connections.get(db, client_id)
    site = db.scalar(select(Site).where(Site.client_id == client_id).with_for_update())
    if site is None:
        db.rollback()
        raise Refused("no_site")
    if service_hold.is_held(db, client_id):
        db.rollback()
        raise Refused("service_hold")
    setup = setup_of(db, client_id, lock=True)
    host = host_of(site.url)
    if with_link and setup is not None and setup.host == host and setup.status != "off":
        return None
    if setup is None:
        setup = SiteSetup(site_id=site.id, client_id=client_id, host=host)
        db.add(setup)
    elif setup.host != host:
        _switch_off(setup)
        setup.host = host
    mark = _account_mark(conn) if _by_link(conn) and conn.status != "revoked" else None
    if ACCOUNT_CHECKED not in chosen and setup.account_mark != mark:
        mark = None
    setup.account_mark = mark
    chosen.discard(ACCOUNT_CHECKED)
    if mark:
        chosen.add(ACCOUNT_CHECKED)
    moment = now()
    setup.status, setup.consent_at, setup.consent_by = "active", moment, user_id
    setup.consent_version, setup.consent_source = version, source
    setup.consent_actions = [a for a in CONSENT if a in chosen]
    setup.needs, setup.checks, setup.next_at, setup.deadline_at = [], 0, moment, moment + DEADLINE
    setup.updated_at = moment
    db.add(AuditLog(client_id=client_id, actor_user_id=user_id, actor_role="client", action="site_setup.start",
                    detail={"actions": setup.consent_actions, "consent_version": version, "source": source}))
    if not with_link:
        db.commit()
    return setup


def allow_plugin(db: Session, client_id, user_id) -> None:
    """Человек нажал «Разрешить» в админке своего WordPress по ссылке клиента: там названы эти три поля (и метатег
    Дзена, его ставит `dzen_setup`), и писать в них плагин дает только выбранному пользователю.
    Добавляем действие к идущей настройке, которую запустил
    сотрудник (в минуту запуска движок сайта еще не известен, и в список оно не попадает). Согласия сотрудника нет:
    не добавляем, настройку не запускаем. Остальной список, срок и отметка аккаунта прежние. Без commit: одна
    транзакция с сохранением доступа (`wp_credentials.save`)."""
    _lock_people(db, client_id, user_id)
    site = db.scalar(select(Site).where(Site.client_id == client_id).with_for_update())
    setup = setup_of(db, client_id, lock=True)
    if (site is None or setup is None or setup.status != "active" or setup.consent_source != "owner"
            or setup.host != host_of(site.url) or "install_wordpress" in setup.consent_actions):
        return
    setup.consent_actions = [a for a in CONSENT if a in setup.consent_actions or a == "install_wordpress"]
    # причины прошлого прохода сложились без этого действия; идущий проход увидит новый срок и повторится сразу
    setup.needs, setup.checks, setup.next_at = [], 0, now()
    setup.updated_at = now()
    db.add(AuditLog(client_id=client_id, actor_user_id=user_id, actor_role="client", action="site_setup.allow_plugin",
                    detail={"actions": setup.consent_actions, "consent_version": setup.consent_version,
                            "by_link": True}))


def allow_blog(db: Session, client_id, user_id) -> None:
    """Сотрудник подключил блог кнопкой, у которой сказано про счетчик: `install_blog` добавляется к согласию, с которым
    он запустил настройку раньше, когда блога еще не было. Согласия сотрудника нет: не добавляем, действие будет в
    списке у кнопки запуска (`_offer`). Без commit: одна транзакция с блогом, строки человека, клиента и сайта держит
    `blog.save`. Домен еще не подтвержден: номер ставить некуда, настройку разбудит `on_blog_opened`."""
    site = site_of(db, client_id)
    setup = setup_of(db, client_id, lock=True)
    if (site is None or setup is None or setup.status == "off" or setup.consent_source != "owner"
            or setup.host != host_of(site.url) or "install_blog" in setup.consent_actions):
        return
    setup.consent_actions = [a for a in CONSENT if a in setup.consent_actions or a == "install_blog"]
    setup.updated_at = now()
    db.add(AuditLog(client_id=client_id, actor_user_id=user_id, actor_role="client", action="site_setup.allow_blog",
                    detail={"actions": setup.consent_actions, "consent_version": setup.consent_version}))
    on_blog_opened(db, client_id)


def on_blog_opened(db: Session, client_id) -> None:
    """Домен блога подтвержден: счетчик ставим ближайшим обходом, до первой статьи, а не через сутки. Законченная
    настройка для этого идет еще раз. Согласия на блог нет или номер в нем уже
    верный либо вписан человеком: ничего не меняем. Без commit."""
    row, site = _open_blog(db, client_id), site_of(db, client_id)
    setup = setup_of(db, client_id, lock=True)  # замок: проход мог как раз закончиться
    if (row is None or site is None or setup is None or setup.status not in ("active", "done")
            or "install_blog" not in setup.consent_actions):
        return
    if row.metrika_id is not None and _blog_lag(db, client_id, site) is None:
        return
    moment = now()
    if setup.status == "done":
        setup.status, setup.deadline_at = "active", moment + DEADLINE
    setup.next_at, setup.checks, setup.updated_at = moment, 0, moment
    db.flush()


def _switch_off(setup: SiteSetup) -> None:
    """Настройка остановлена, согласие снято. Журнал остается: по нему работает отмена."""
    setup.status, setup.next_at, setup.deadline_at = "off", None, None
    setup.consent_at = setup.consent_by = setup.consent_version = setup.consent_source = None
    setup.consent_actions, setup.needs, setup.checks = [], [], 0
    setup.account_mark = None
    setup.code_seen_at = setup.data_seen_at = setup.checked_at = None
    setup.updated_at = now()


def stop(db: Session, client_id, *, user_id) -> None:
    """Остановить настройку и отозвать согласие. Уже сделанное остается, отмена отдельной кнопкой у каждой записи."""
    _lock_people(db, client_id, user_id)
    setup = setup_of(db, client_id, lock=True)
    if setup is None or setup.status == "off":
        db.rollback()
        return
    _switch_off(setup)
    db.add(AuditLog(client_id=client_id, actor_user_id=user_id, actor_role="client", action="site_setup.stop",
                    detail={}))
    db.commit()


def check_now(db: Session, client_id, closed: int | None = None) -> bool:
    """«Проверить сейчас»: проход вне очереди, не чаще CHECK_INTERVAL. False: настройка уже закончена (обход успел, пока
    кнопка была на экране), проверять нечего, и это не отказ.
    closed: человек закрыл наш запрос с этим номером, доступа к репозиторию у нас нет, и сами мы этого не увидим. Верим
    его слову и больше не просим; вернется доступ, судьбу запроса все равно прочитаем (_install_repo)."""
    setup = setup_of(db, client_id, lock=True)
    if setup is not None and setup.status == "done":
        db.rollback()
        return False
    if setup is None or setup.status != "active":
        db.rollback()
        raise Refused("not_active")
    if restore_guard.outbound_block(db) is not None:  # прохода не будет, ждать итога нечего
        db.rollback()
        raise Refused("restore_hold")
    moment = now()
    told = closed is not None and _closed_by_person(db, setup, closed)
    if not told and setup.checked_at is not None and moment - setup.checked_at < timedelta(seconds=CHECK_INTERVAL):
        db.rollback()
        raise Refused("rate_limited", 429, CHECK_INTERVAL)
    setup.checks, setup.next_at = 0, moment
    db.commit()
    return True


def _closed_by_person(db: Session, setup: SiteSetup, number: int) -> bool:
    """Отметить последний запрос в репозиторий закрытым со слов человека. False: отмечать нечего (другой номер, уже
    отмечен или принят). Без commit."""
    op = _last_op(db, setup.site_id, setup.host, "install_repo")
    if op is None or op.resource != str(number):
        return False
    db.refresh(op, with_for_update=True)
    if op.status != "done" or op.after.get("merged") or op.after.get("closed_by_person"):
        return False
    op.after, op.updated_at = {**op.after, "closed_by_person": True}, now()
    return True


def _google():
    from echo_api import google_site  # google_site -> site_setup: импорт на месте, без цикла

    return google_site


def nudge(db: Session, client_id, *, counter_changed: bool = False, account_changed: bool = False,
          access_renewed: bool = False) -> None:
    """Человек сделал свою часть (подключил Яндекс, выбрал счетчик, подключил WordPress или репозиторий): ближайший
    обход пройдет сразу. Без commit. Настройка не запущена: ничего не меняется."""
    _google().nudge(db, client_id)
    values = {"next_at": func.now(), "checks": 0, "updated_at": func.now()}
    if access_renewed:  # причины прошлого прохода относились к прежнему доступу: не просим подключить уже подключенное
        values["needs"] = []
    if counter_changed or account_changed:  # «код найден» и «данные идут» относились к прежнему счетчику; код на сайте
        # от аккаунта не зависит, а данные и права в Вебмастере видны не каждому: законченную настройку проверяем снова
        db.execute(update(SiteSetup).where(SiteSetup.client_id == client_id).values(
            data_seen_at=None, **({"code_seen_at": None} if counter_changed else {})))
        db.execute(update(SiteSetup).where(SiteSetup.client_id == client_id, SiteSetup.status == "done").values(
            status="active", deadline_at=func.now() + _seconds(DEADLINE)))
    db.execute(update(SiteSetup).where(SiteSetup.client_id == client_id, SiteSetup.status == "active").values(**values))
    if access_renewed:  # отказ относился к прежнему доступу; идущая запись тоже начата с ним
        db.execute(update(SiteSetupOp).where(
            SiteSetupOp.client_id == client_id, SiteSetupOp.action.in_(("counter_create", GOALS)),
            SiteSetupOp.status.in_(("sent", "failed")))
            .values(after=SiteSetupOp.after.op("||")(cast({RENEWED: True}, JSONB))))


def resume(db: Session, client_id, runner=None, deps=None) -> None:
    """После возврата из Яндекса: запущенная настройка продолжается сразу, не дожидаясь обхода."""
    setup = setup_of(db, client_id)
    active = setup is not None and setup.status == "active"
    db.rollback()
    if active:
        submit(client_id, runner, deps)


def on_site_changed(db: Session, client_id, new_url: str) -> None:
    """Адрес сайта в кабинете сменился: согласие было для прежнего. Без commit (одна транзакция с сохранением сайта)."""
    _google().on_site_changed(db, client_id, new_url)
    setup = setup_of(db, client_id, lock=True)
    if setup is not None and setup.host != host_of(new_url):
        _switch_off(setup)
        setup.host = host_of(new_url)


def on_owner_changed(db: Session, client_id) -> bool:
    """Проект передали другому сотруднику: согласие давал прежний. Журнал и отмена остаются. Без commit (одна
    транзакция с передачей). True: настройка шла и остановлена."""
    _google().forget(db, client_id)
    setup = setup_of(db, client_id, lock=True)
    if setup is None or setup.status == "off":
        return False
    _switch_off(setup)
    return True


def _undo_problem(db: Session, op: SiteSetupOp, host: str | None) -> str | None:
    """Почему операцию нельзя отменить кнопкой; None: можно."""
    if op.action not in INSTALL:
        return "not_undoable"
    if op.host != host:
        return "site_changed"  # доступы прежнего сайта стерты вместе со сменой адреса
    stale = op.status == "rolling_back" and op.updated_at < now() - LEASE  # отмену оборвал перезапуск: можно продолжить
    if op.status != "done" and not stale:
        return "wrong_state"
    last = _last_op_done(db, op)
    return None if last == op.id else "not_last"


def _last_op_done(db: Session, op: SiteSetupOp):
    return db.scalar(select(SiteSetupOp.id).where(
        SiteSetupOp.site_id == op.site_id, SiteSetupOp.host == op.host, SiteSetupOp.action == op.action,
        SiteSetupOp.status.in_(("done", "rolling_back"))).order_by(SiteSetupOp.created_at.desc()).limit(1))


def undo(db: Session, client_id, op_id, *, user_id, runner=None, deps=None) -> None:
    """Отменить наше изменение на сайте. Действует и после остановки, отзыва согласия и окончания срока наблюдения.
    Настройка при этом останавливается: иначе следующий проход поставил бы код снова."""
    try:
        key = uuid.UUID(str(op_id))
    except ValueError:
        raise Refused("not_found", 404) from None
    op = db.scalar(select(SiteSetupOp).where(SiteSetupOp.id == key, SiteSetupOp.client_id == client_id))
    if op is None:
        raise Refused("not_found", 404)
    if service_hold.is_held(db, client_id, service_hold.FULL):
        raise Refused("service_hold")
    if restore_guard.outbound_block(db) is not None:
        raise Refused("restore_hold")
    site = site_of(db, client_id)
    problem = _undo_problem(db, op, None if site is None else host_of(site.url))
    if problem:
        raise Refused(problem)
    lease = _take_lease(db, op.site_id)
    if lease is None:
        raise Refused("busy", 409, 30)
    if not svc.lock_owner(db, user_id, client_id):  # проект передали, пока ждали аренду
        db.rollback()
        _drop_lease(db, op.site_id, lease)
        raise Refused("owner_only", 403)
    # сначала настройка, потом журнал: так же берет их «Запрос закрыт»
    setup = db.get(SiteSetup, op.site_id, populate_existing=True, with_for_update=True)
    taken = db.execute(update(SiteSetupOp).where(SiteSetupOp.id == op.id, SiteSetupOp.status == op.status,
                                                 SiteSetupOp.updated_at == op.updated_at).values(
        status="rolling_back", error=None, undone_by=user_id, updated_at=func.now())).rowcount
    if taken != 1:
        db.rollback()
        _drop_lease(db, op.site_id, lease)
        raise Refused("wrong_state")
    _switch_off(setup)
    db.add(AuditLog(client_id=client_id, actor_user_id=user_id, actor_role="client", action="site_setup.undo",
                    object_id=str(op.id), detail={"action": op.action}))
    db.commit()
    deps = deps or _deps
    try:
        (runner or _runner).submit(lambda: _undo_job(op.id, lease, deps))
    except Exception:  # noqa: BLE001 - служба останавливается: запись снова «сделано», отмену можно нажать еще раз
        _finish_op(db, op.id, ("rolling_back",), "done", error="undo_unavailable")
        _drop_lease(db, op.site_id, lease)
        raise Refused("busy", 503, 30) from None


def _drop_lease(db: Session, site_id, lease) -> None:
    db.execute(update(SiteSetup).where(SiteSetup.site_id == site_id, SiteSetup.lease_token == lease)
               .values(lease_token=None, lease_until=None))
    db.commit()


def _undo_job(op_id, lease, deps) -> None:
    factory = deps.factory()
    with factory() as db:
        op = db.get(SiteSetupOp, op_id)
        db.expunge(op)
    try:
        error, extra = {"install_blog": _undo_blog, "install_wordpress": _undo_wordpress,
                        "install_repo": _undo_repo}[op.action](factory, deps, op)
    except Exception as e:  # noqa: BLE001
        log.error("отмена настройки сайта клиента %s: ошибка %s", op.client_id, type(e).__name__)
        error, extra = "undo_unavailable", {}
    with factory() as db:
        if error is None:
            _finish_op(db, op.id, ("rolling_back",), "rolled_back", undone_at=func.now(), after={**op.after, **extra})
        else:
            # код остался на сайте: запись снова «сделано» с причиной, кнопку можно нажать еще раз (сравнение прежних
            # значений делает повтор безопасным)
            _finish_op(db, op.id, ("rolling_back",), "done", error=error)
        _drop_lease(db, op.site_id, lease)


def _undo_blog(factory, deps, op) -> tuple[str | None, dict]:
    with factory() as db:
        row = blog.get(db, op.client_id)
        if row is None or row.metrika_id is None:
            return None, {}  # блога или счетчика в нем уже нет
        old = int(op.before["metrika_id"]) if op.before.get("metrika_id") else None
        return (None if _set_blog(db, op.client_id, int(op.after["metrika_id"]), old) else "changed_since"), {}


def _undo_wordpress(factory, deps, op) -> tuple[str | None, dict]:
    with factory() as db:
        loaded = wp_credentials.load(db, op.client_id)
    if loaded is None:
        return "no_access", {}
    with deps.wordpress(loaded[0]) as adapter:
        try:
            have = adapter.connect_state()["values"]
            if _has(have, op.before, op):
                return None, {}
            if not _has(have, op.after, op):
                return "changed_since", {}
            adapter.connect_write(have, {k: op.before[k] if op.before[k] != op.after[k] else v
                                         for k, v in have.items()})
        except EditError as e:
            if e.code == "not_found":  # плагин удалили или закрыли REST API, а код он все еще выводит: решает страница
                return _undo_seen_on_page(factory, deps, op), {}
            if e.code == "conflict":
                return "changed_since", {}
            if not e.sent:
                return "no_access" if e.code in ("auth", "forbidden") else "undo_unavailable", {}
        try:  # исход подтверждает чтение
            return (None if _has(adapter.connect_state()["values"], op.before, op) else "undo_unavailable"), {}
        except EditError:
            return "undo_unavailable", {}


def _undo_seen_on_page(factory, deps, op) -> str | None:
    """Плагин не отвечает. None: нашего кода на главной уже нет. Есть или страницу не прочитать: отмены не было."""
    with factory() as db:
        url = site_of(db, op.client_id).url
    if not site_check.try_acquire():
        return "undo_unavailable"
    try:
        view = site_check.view_of(deps.probe(url), url)
    finally:
        site_check.release()
    counters, tags = view.get("counters") or {}, view.get("verification") or {}
    if view.get("status") != "ok" or counters.get("status") in (None, "no_data"):
        return "undo_unavailable"
    metrika = op.after["metrika_id"] != op.before["metrika_id"] and op.after["metrika_id"] in counters.get("ids", ())
    tag = op.after["yandex_verification"] != op.before["yandex_verification"] and tags.get("yandex") is not False
    return "plugin_silent" if metrika or tag else None


def _undo_repo(factory, deps, op) -> tuple[str | None, dict]:
    """Запрос не принят: закрываем. Принят: отправляем обратный запрос, на сайте код уберет его принятие владельцем."""
    try:
        repo, name = _open_repo(factory, deps, op.client_id)
        if name != op.after["repo"]:
            return "no_access", {}
        try:
            pull = repo.pull(op.id.hex)
            if pull is None or pull.state == "closed":
                return None, {}
            if pull.state == "open":
                repo.close_pull(pull, op.id.hex)
                return None, {}
            try:
                back = _propose(repo, "undo-" + op.id.hex, op.after["path"], op.after["code"], site_template.remove,
                                "Echo AI: убрать " + _title(site_template.contents(op.after["code"])), UNDO_BODY)
            except site_template.TemplateError as e:
                if e.code == "template_no_block":  # вставку уже убрали руками
                    return None, {}
                raise
            return None, {"undo_pull": back.number}
        finally:
            repo.close()
    except site_template.TemplateError as e:
        return ("undo_unavailable" if e.code in ("unavailable", "rate_limited") else e.code), {}


# ---------- обход по расписанию (поток в процессе API, отдельной службы нет) ----------

def due(db: Session, limit: int = SWEEP_BATCH) -> list:
    return db.scalars(select(SiteSetup.client_id).where(
        SiteSetup.status == "active", SiteSetup.next_at <= func.now(),
        or_(SiteSetup.lease_until.is_(None), SiteSetup.lease_until < func.now()))
        .order_by(SiteSetup.next_at).limit(limit)).all()


def sweep_once(runner=None, deps=None) -> int:
    deps = deps or _deps
    with deps.factory()() as db:
        clients = due(db)
        db.rollback()
    for client_id in clients:
        submit(client_id, runner, deps)
    return len(clients)


def _swept(module) -> int:
    """Поставить проходы и забрать итоги прежних: сколько получилось."""
    module.sweep_once()
    return module.passes.take()


def _sweep_loop(interval: int, first: int) -> None:
    time.sleep(first)
    while True:
        for job, module in (("site_setup", sys.modules[__name__]), ("google_site", _google())):
            try:
                job_health.sweep(job, partial(_swept, module))
            except Exception:  # noqa: BLE001 - база недоступна: следующий обход
                log.warning("настройка сайтов: обход %s не выполнен (%s)", job, type(sys.exc_info()[1]).__name__)
        time.sleep(interval)


_sweeper_lock = threading.Lock()
_sweeper: threading.Thread | None = None


def start_sweeper(interval: int = SWEEP_INTERVAL, first: int = SWEEP_FIRST) -> bool:
    """Поток обхода в процессе API (служба одна). Выключатель ECHO_SITE_SETUP_SWEEP=off."""
    global _sweeper
    on = os.getenv("ECHO_SITE_SETUP_SWEEP", "on").strip().lower() != "off"
    for job in ("site_setup", "google_site"):
        job_health.watch(job, on)
    if not on:
        return False
    with _sweeper_lock:
        if _sweeper is not None and _sweeper.is_alive():
            return False
        _sweeper = threading.Thread(target=_sweep_loop, args=(interval, first), name="site-setup-sweep", daemon=True)
        _sweeper.start()
    return True


# ---------- кабинет ----------

def _iso(value):
    return value.isoformat() if value else None


def values_of(site: Site) -> dict:
    """Готовый код для ручной установки: счетчик и метатег. None: значения еще нет."""
    counter = str(site.metrika_counter_id) if site.metrika_counter_id else None
    uin = site.wm_uin if site.wm_uin and UIN_RE.fullmatch(site.wm_uin) and wm.host_matches(site) else None
    return {"counter_id": counter,
            "counter_code": None if counter is None else "<script>%s</script>" % site_template.metrika_js(counter),
            "verification_code": uin,
            "verification_tag": None if uin is None else wm.instructions(uin, site.url)["META_TAG"]["code"]}


def _offer(db: Session, client_id, site: Site, channel: str, conn, setup: SiteSetup | None) -> list[str]:
    """Действия, которые имеют смысл для этого сайта сейчас (на них владелец и соглашается)."""
    out = []
    create = site.metrika_counter_id is None and y.write_enabled()  # по ссылке еще нужно разрешение самого клиента
    if create:
        out.append("counter_create")
    if create or y.write_enabled() and _reading_off(db, client_id, site.metrika_counter_id):
        out.append(READING)  # у нового счетчика сразу, у прежнего, только когда настройка мешает
    # цели прежнего счетчика еще не смотрели: разрешение берем сразу, иначе о нем пришлось бы спрашивать второй раз
    if create or y.write_enabled() and not _foreign(setup) and (
            _lacks_goals(db, site) or setup is None and lead_goals.state(site) is None):
        out.append(GOALS)
    if not (site.wm_state == "VERIFIED" and wm.host_matches(site)):
        out.append("webmaster_add")
    row = blog.get(db, client_id)
    # на пустой блог разрешение берем и до подтверждения домена: иначе о нем пришлось бы спрашивать второй раз.
    # Прежний наш номер предлагаем заменить; счетчик сайта заведен для другого адреса: сначала разбираются с ним
    if row is not None and row.enabled and (row.metrika_id is None or row.verified_at is not None
                            and row.metrika_id != site.metrika_counter_id
                            and not _foreign(setup) and _put_by_us(db, site.id, host_of(site.url), row.metrika_id)):
        out.append("install_blog")
    if channel == "wordpress":
        out.append("install_wordpress")
    if channel == "repo":
        out.append("install_repo")
    if create:
        out.append("counter_new")
    if _unproven(db, conn, site, setup):
        out.append(ACCOUNT_CHECKED)
    return out


def _foreign(setup: SiteSetup | None) -> bool:
    """Последний проход не признал выбранный счетчик счетчиком этого сайта: никуда его не ставим и не предлагаем."""
    return setup is not None and any(
        n["code"] in (OTHER_ADDRESS, "counter_no_access")
        or n["code"] == "install_code" and n.get("reason") in ("other_site", "site_unknown") for n in setup.needs)


def _op_view(db: Session, op: SiteSetupOp, host: str) -> dict:
    pull = op.after.get("undo_pull")
    url = None
    if op.action == "install_repo" and op.resource and op.after.get("repo"):
        url = _pull_url(op.after["repo"], pull if pull else int(op.resource))
    return {"id": str(op.id), "action": op.action, "status": op.status, "error": op.error,
            "resource": op.resource if op.action != "webmaster_add" else None, "url": url, "undo_pull": pull,
            "at": _iso(op.created_at), "undone_at": _iso(op.undone_at), "by": op.actor_role,
            "can_undo": _undo_problem(db, op, host) is None}


def _needs_now(db: Session, client_id, setup: SiteSetup, conn, lag: str | None) -> list[dict]:
    """Причины для карточки. Доступ к Яндексу отозван или перестал работать: это единственная причина, и для законченной
    настройки тоже (обход ее не берет), прежние причины относились к прежнему доступу. У законченной настройки других
    причин нет, кроме прежнего счетчика в блоге (lag): тогда это не «Готово». Идущая: причины последнего прохода.
    Яндекс уже подключен: подключать не просим, даже если проход еще не прошел заново. Клиент еще может подтвердить
    его по действующей ссылке: ждем клиента, сотрудника подключать не просим. После «Пропустить», отключения и отказа
    `missing` нужен сотрудник."""
    connected = conn is not None and conn.status == "active"
    needs = [n for n in setup.needs if n["code"] != BLOG_LAG or lag]  # номер в блоге с тех пор могли сменить
    if conn is not None and conn.status not in ("active", "revoked"):
        return [{"code": "reconnect_yandex", **({"link": True} if _by_link(conn) else {})}]
    if not connected and (conn is not None or setup.status == "done"):
        needs = [{"code": "connect_yandex"}]
    elif setup.status == "done":
        return [{"code": BLOG_LAG}] if lag else []
    plugin = [n for n in needs if n["code"] == "install_plugin" and not n.get("connected")]
    if plugin:  # плагин может поставить сам клиент: на странице действующей ссылки этот шаг есть
        link = access_invites.statuses(db, client_id)
        if link is not None and link["active"]:
            needs = [{**n, "link": True} if n in plugin else n for n in needs]
    if not any(n["code"] == "connect_yandex" for n in needs):
        return needs
    if connected:
        return [n for n in needs if n["code"] != "connect_yandex"]
    link = access_invites.statuses(db, client_id)
    status = link["steps"]["yandex"]["status"] if link is not None and link["active"] else None
    mark = ({"link": True} if status in ("pending", "waiting", "failed")
            else {"skipped": True} if status == "skipped" else {})  # отложил клиент: сотруднику нужны варианты
    return [{**n, **mark} if n["code"] == "connect_yandex" else n for n in needs]


CODE_NEEDS = frozenset(("install_code", "install_plugin", "allow_plugin", "approve_repo_pr"))
WM_STUCK = frozenset(("connect_yandex", "add_webmaster", "grant_webmaster", "webmaster_limit", "webmaster_other_code"))


def confirms_webmaster(db: Session, site: Site) -> bool:
    """Права на сайт в Вебмастере подтвердит идущая настройка, когда на сайте появится код: о нем просит ее карточка.
    Подтвержденные раньше права настройка заново не проверяет. Вебмастеру мешает другое или
    клиент дал доступ только на чтение: сами не подтвердим."""
    setup, conn = setup_of(db, site.client_id), connections.get(db, site.client_id)
    codes = {n["code"] for n in setup.needs} if setup is not None else set()
    return (setup is not None and setup.status == "active" and setup.host == host_of(site.url)
            and site.wm_state != "VERIFIED" and "webmaster_add" in (setup.consent_actions or ())
            and bool(codes & CODE_NEEDS) and not codes & WM_STUCK
            and conn is not None and conn.status == "active" and _may_write_account(conn, setup))


def view(db: Session, client_id) -> dict:
    """Карточка «Настройка сайта». Только база, внешних вызовов нет."""
    site, setup = site_of(db, client_id), setup_of(db, client_id)
    if site is None:
        return {"site": None}
    probe = site_check.last(db, client_id)
    if not isinstance(probe, dict) or host_of(probe.get("url")) != host_of(site.url):
        probe = None
    channel, host = channel_of(db, client_id, site, probe), host_of(site.url)
    if setup is not None and setup.host != host:
        setup = None  # настройка прежнего адреса к этому сайту не относится
    verified = site.wm_state == "VERIFIED" and wm.host_matches(site)
    ops = db.scalars(select(SiteSetupOp).where(SiteSetupOp.client_id == client_id)
                     .order_by(SiteSetupOp.created_at.desc()).limit(JOURNAL_LIMIT)).all()
    conn = connections.get(db, client_id)
    connected = conn is not None and conn.status == "active"
    lag = _blog_lag(db, client_id, site)
    going = setup if setup is not None and setup.status in ("active", "done") else None
    needs = _needs_now(db, client_id, going, conn, lag) if going is not None else []
    # просим проверить или поставить счетчик: прежняя отметка о коде уже ничего не доказывает
    was_seen = setup is not None and setup.code_seen_at is not None
    doubt = (*COUNTER_REASONS, "metrika_silent") if was_seen else COUNTER_REASONS
    asked = any(n["code"] == "install_code" and n.get("reason") in doubt for n in needs)
    # «данные идут» это последняя проверка, а не «когда-то были»: ноль, сбой и потеря доступа отметку прячут
    flowing = bool(setup is not None and setup.data_seen_at and (
        setup.status == "done" or setup.checked_at is None or setup.data_seen_at >= setup.checked_at))
    return {
        "site": site.url,
        "host": host,
        "status": setup.status if setup is not None else "off",
        "busy": bool(setup is not None and setup.lease_until is not None and setup.lease_until > now()),
        "held": service_hold.is_held(db, client_id),
        "yandex": connected,
        "channel": channel,
        "consent": None if setup is None or setup.consent_at is None else {
            "at": _iso(setup.consent_at), "actions": setup.consent_actions,
            "version": CONSENT_VERSION if setup.consent_version in SAME_CONSENT else setup.consent_version,
            "source": setup.consent_source},
        "offer": {"version": CONSENT_VERSION, "actions": [
            {"code": a, "text": CONSENT[a], "separate": a in SEPARATE}
            for a in _offer(db, client_id, site, channel, conn, setup)]},
        "steps": {
            "counter": site.metrika_counter_id is not None,
            "webmaster": verified,
            "code": bool(setup is not None and (setup.code_seen_at or setup.data_seen_at) and not asked),
            # «данные идут» говорит о настоящем: без доступа мы их не получаем. Отметка остается, с доступом вернется
            "data": connected and flowing,
        },
        "needs": needs,
        "values": values_of(site),
        "blog_counter": lag,  # в блоге прежний номер, поставленный нами
        "checked_at": _iso(setup.checked_at) if setup is not None else None,
        "next_at": _iso(setup.next_at) if setup is not None else None,
        "deadline_at": _iso(setup.deadline_at) if setup is not None else None,
        "journal": [_op_view(db, op, host) for op in ops],
    }


def plugin_zip() -> bytes:
    """Архив плагина для WordPress. Одинаковый у всех клиентов: значений и ключей в нем нет."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for path in sorted(PLUGIN_DIR.iterdir()):
            info = zipfile.ZipInfo("echo-ai-connect/" + path.name, (2026, 12, 21, 0, 0, 0))
            info.compress_type, info.external_attr = zipfile.ZIP_DEFLATED, 0o644 << 16
            z.writestr(info, path.read_bytes())
    return buf.getvalue()
