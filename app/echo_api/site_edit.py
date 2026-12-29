"""Безопасная правка сайта клиента на WordPress (Issue #365, решение 109).

Что это: исправить найденное планом оптимизации (#364) в записи, которую опубликовали мы: заголовок (title) или краткое
описание (excerpt). Больше ничего: страницы клиента, меню, тема, плагины, тело записи и поля SEO-плагинов не трогаются.

Правила (распоряжение владельца 14.12.2026, шаг 3, Issue #181):
- Разрешение клиента по функции: по умолчанию выключено, включает и выключает только владелец клиента. Нет разрешения:
  ни предложения, ни согласования, ни одного запроса к сайту (откат уже сделанной правки клиент может нажать и после
  выключения: возврат прежнего значения это его явное действие, а не новая правка; сверка неизвестного исхода только
  читает запись). Смена сайта клиента выключает разрешение (on_site_changed).
- Правка идет через предпросмотр: предложение читает запись, показывает «было / станет» и ждет согласия владельца. Согласие
  привязано к предпросмотру (before_sha): если запись успела измениться, согласие не действует, нужен новый предпросмотр.
- Править можно только запись, созданную нашим публикатором: строка publication этого клиента и сайта, площадка та же, что
  сейчас подключена, адрес записи совпадает, в теле записи наш маркер. Чужие записи и страницы адаптером не правятся.
- До правки прежнее значение и снимок записи сохраняются у нас, после правки запись читается заново и сверяется: поле
  стало таким, как согласовано, остальное (текст, рубрики, slug, статус, адрес) не изменилось. Иначе автоматический откат
  и статус failed. Исход записи неизвестен (обрыв): статус unknown, решает сверка кнопкой «проверить».
- Пределы: одна правка за запуск, одно действие на сайт за раз, не больше MAX_PER_DAY записей на сайт за 24 часа,
  не больше MAX_PROPOSALS_PER_HOUR предложений в час (каждое читает сайт), не больше MAX_OPEN открытых предложений.
- Журнал (site_edit_event): действие, исход, короткий код, номера; без паролей, адресов и ответов сайта.
- Откат одной кнопкой: возвращает прежнее значение, только если поле все еще такое, каким сделали его мы.

Старые записи сайта (Issue #1590, решение 1598): те же правка, сверка и возврат для записи, которую опубликовали не мы.
Отличия: свое разрешение, это отметка «старые записи» в плагине при подключении (_old_by_access, решение 1639) или текст
OLD_VERSION в кабинете, выключенное человеком само не включается; предлагает и согласует сотрудник Echo AI,
запись находит по адресу; только post и publish, без пароля; перед каждой записью плагин на сайте подтверждает, что
правка заголовка не вырежет часть текста (adapter.keeps_text). Такая правка: publication_id пуст.
Только у старых записей есть третье поле, link: одна внутренняя ссылка в тексте (этап 2). Место подбирает
сервер (publishing/wp_links.py), а вставляет и убирает ссылку плагин на сайте: сам текст мы не отправляем никогда.

Поле text (этап 4) это новый текст всей статьи по тому же адресу. Сотрудник читает запись (read_text), пишет текст, видит
прежний и новый рядом (text_view). Видео, формы и скрипты переносит плагин (publishing/wp_text.py), прежний текст лежит у
нас и возвращается целиком. Нужно свое разрешение: text_allowed и отметка плагина 1.6.0.

Поля merge и trash (этапы 5 и 6) убирают саму статью: ее адрес ведет на другую или запись лежит в корзине. Чем такая
правка отличается от остальных: site_retire.

Без человека (Issue #1605, page_improve): заголовок слабой записи меняет и при нужде возвращает сам Echo AI. Признак
auto, согласием служит та же отметка или нынешний текст разрешения (auto_allowed). Он касается и старых записей, и статей Echo AI на сайте;
пределы, сверка, плагин и защита чужих изменений те же, что у правок сотрудника.
"""
import hashlib
import html
import json
import logging
import os
import re
import sys
import threading
import unicodedata
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
from datetime import timedelta
from urllib.parse import parse_qsl, unquote, urlsplit

from sqlalchemy import and_, func, or_, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from echo_api import access, client_seat, crypto, page_trials, service_hold, work_access, wp_credentials
from echo_api.database import session_factory
from echo_api.domain_names import ascii_domain
from echo_api.models import (
    AppUser,
    Article,
    Client,
    Publication,
    Site,
    SiteEdit,
    SiteEditEvent,
    SiteEditSetting,
    now,
)
from echo_api.publishing import live_page, page_links, restore_guard, wp_links, wp_text
from echo_api.publishing.base import fit_target
from echo_api.publishing.channels import wordpress_target
from echo_api.publishing.page_file import PageFileError
from echo_api.publishing.wordpress import EDIT_FIELDS, EditError, PostState, WordPressAdapter

log = logging.getLogger("echo_api.site_edit")

# версия текста разрешения на старые записи (блок old-posts-text в web/src/oldPosts.ts): меняется вместе с текстом
OLD_VERSION = "2026-12-30.1"
TEXT_VERSIONS = ("2026-12-29.1", OLD_VERSION)  # эти тексты разрешают переписывать статью
AUTO_VERSIONS = ("2026-12-24.3", *TEXT_VERSIONS)  # эти тексты разрешают менять заголовки слабых записей без согласия на каждую
# первый текст сам по себе разрешал только правки с согласия сотрудника; с отметкой в плагине это не важно (_old_by_access)
OLD_VERSIONS = ("2026-12-24.2", *AUTO_VERSIONS)
NO_CHOICE = "none"  # доступ меняли, о старых записях человек не решал: действует отметка в плагине
LINK = "link"  # поле правки: внутренняя ссылка в тексте старой записи
TEXT = "text"  # поле правки: новый текст старой записи
MERGE, TRASH = "merge", "trash"  # поля правки: старая статья уходит (site_retire)
RETIRE = (MERGE, TRASH)
LOCK_KEY = 365_001  # первый ключ advisory-блокировки (364_001, 55_001, 110_001, 55_202 заняты другими модулями)
LIMITS = {"title": 200, "excerpt": 500}  # знаков в новом значении
PROPOSAL_TTL = timedelta(hours=72)
MAX_PER_DAY = 5            # записей на сайт за 24 часа (считаются все начатые, в том числе неудачные)
MAX_PROPOSALS_PER_HOUR = 10  # предложений на сайт в час: каждое читает сайт клиента
MAX_OPEN = 20              # открытых предложений на сайт
MAX_ROLLBACKS_PER_EDIT = 2   # записей отката одной правки (откат и сверка по кругу не обходят суточный предел)
MAX_ROLLBACKS_PER_DAY = 2 * MAX_PER_DAY  # записей отката на сайт за 24 часа
STALE_SECONDS = 600        # действие без шагов дольше этого считается оборванным: unknown, сверка кнопкой
CALL_DEADLINE = 100.0      # секунд на один вызов сайта (на действие их до четырех: чтение, запись, чтение, откат)
WORKERS = 2
MAX_PENDING = 8            # действий в очереди и в работе в процессе, дальше 503 busy
MAX_READERS = 4            # одновременных чтений сайта запросами кабинета (предложения), дальше 503 busy; у одного сайта одно
SETTLE = timedelta(minutes=3)  # столько после отправки записи прежнее значение на сайте еще не значит «не применилась»
LIST_LIMIT = 200  # вернуть прежнее можно только у правки из списка: это сорок дней при пяти в сутки
EVENT_LIMIT = 50
ELIGIBLE_LIMIT = 200
# пункты плана оптимизации, которые закрывает правка заголовка или краткого описания записи
EDIT_ITEMS = frozenset(("title_missing", "title_length", "title_duplicate", "description_missing", "description_length"))
BASIS_RE = re.compile(r"^[a-z][a-z0-9_]{0,38}$")
ACTIVE_STATES = ("applying", "rolling_back")
_BAD_CHARS = frozenset({"Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp"})
_POST_ID_RE = r"^[0-9]{1,12}$"

NOTE = ("Безопасная правка меняет только заголовок и краткое описание записей, опубликованных Echo AI, и только после вашего "
        "согласия на каждую правку, кроме заголовков слабых записей, если вы отдельно разрешили менять их нам самим. Что станет описанием страницы для поиска, зависит от темы и плагинов сайта: мы меняем "
        "поле записи и проверяем его на сайте, а не обещаем вид сниппета и позиции.")


class Refused(Exception):
    """Правка отклонена до обращения к сайту (или обращение не удалось). code для кабинета, status HTTP, extra в тело."""

    def __init__(self, code: str, status: int = 409, **extra):
        super().__init__(code)
        self.code, self.status, self.extra = code, status, extra


def _require_serving(db: Session, client_id) -> None:
    """Правки сайта стоят при остановке по заявке на удаление и статусу клиента (service_hold, #627, ступень «легкая»):
    до обращения к сайту клиента. Не пауза публикаций: ее снимает кнопка админа, остановку нет.
    Стоят они и после восстановления базы из копии (#1811): снятое потом разрешение, смену доступа и сделанные правки
    копия не помнит."""
    if service_hold.service_hold(db, client_id) is not None:
        db.rollback()
        raise Refused("service_hold")
    if _restored(db):
        db.rollback()
        raise Refused("restore_hold")


def _restored(db: Session) -> bool:
    return restore_guard.outbound_block(db) is not None


def _require_paid_edit(db: Session, client_id) -> None:
    _require_serving(db, client_id)
    if not work_access.allows(db, client_id, "edit"):
        raise Refused("work_unavailable")


# ---------- пул действий и слоты ----------

class Runner:
    """Потоки действий на сайте: WORKERS одновременно, остальные ждут (очередь ограничена MAX_PENDING слотами)."""

    def __init__(self, workers: int = WORKERS):
        self._pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="site-edit")

    def submit(self, fn) -> None:
        self._pool.submit(fn)


class InlineRunner:
    """Для тестов: выполняет сразу."""

    def submit(self, fn) -> None:
        fn()


_runner = Runner()
_job_slots = threading.BoundedSemaphore(MAX_PENDING)
_read_slots = threading.BoundedSemaphore(MAX_READERS)
_reading: set = set()  # сайты, которые сейчас читает предложение (в этом процессе)
_reading_lock = threading.Lock()


@contextmanager
def _reader(site_id):
    """Место для чтения сайта предложением. У сайта оно одно: медленный сайт не занимает места остальных, а проверка
    часового предела и отметка о чтении этого сайта идут подряд, второй запрос между ними не вклинится."""
    with _reading_lock:
        if site_id in _reading or not _read_slots.acquire(blocking=False):
            raise Refused("busy", 503, retry_after=30)
        _reading.add(site_id)
    try:
        yield
    finally:
        with _reading_lock:
            _reading.discard(site_id)
        _read_slots.release()


def get_runner():
    return _runner


def release_job() -> None:
    _job_slots.release()


class Editor:
    """Адаптер WordPress клиента для правки. Тесты подменяют adapter_factory (поддельный сайт, настоящих запросов нет) и
    fetcher_factory (что видит посетитель, live_page)."""

    def __init__(self, adapter_factory=None, fetcher_factory=None):
        self._factory = adapter_factory or self._real
        self._fetcher = fetcher_factory

    def head(self, url: str) -> live_page.Head:
        return live_page.head(url, fetcher_factory=self._fetcher)

    def moved(self, url: str, target: str | None) -> str:
        return live_page.moved(url, target, fetcher_factory=self._fetcher)

    @staticmethod
    def _real(creds):
        # секрет метки здесь не нужен (адаптер только читает и правит записи) и сюда не передается (решения 109, 1906)
        return WordPressAdapter(creds, marker_secret=os.urandom(32))

    def open(self, db: Session, client_id):
        """Адаптер по действующему доступу текущего сайта клиента. Нет доступа или адрес не годится: Refused no_access."""
        try:
            loaded = wp_credentials.load(db, client_id)
        except crypto.KeyUnavailable:
            raise Refused("storage_unavailable", 503) from None
        except crypto.CryptoError:
            raise Refused("reconnect_needed") from None
        if loaded is None:
            raise Refused("no_access")
        try:
            return self._factory(loaded[0])
        except ValueError:
            raise Refused("no_access") from None


def get_editor() -> Editor:
    return Editor()


# ---------- текст правки ----------

def normalize_value(field: str, raw) -> str:
    """Новое значение: одна строка без разметки, без управляющих и невидимых знаков, 1..LIMITS[field] знаков."""
    if field not in LIMITS or not isinstance(raw, str):
        raise Refused("bad_value", 422)
    if any(unicodedata.category(ch) in _BAD_CHARS and ch not in "\t\n\r" for ch in raw):
        raise Refused("bad_value", 422)
    value = " ".join(raw.split())
    if not 1 <= len(value) <= LIMITS[field] or "<" in value or ">" in value:
        raise Refused("bad_value", 422)
    return value


def _canon(value: str) -> str:
    """Сравнение значения поля с сайта: WordPress хранит сущности (&amp;), пробелы схлопываем."""
    return " ".join(html.unescape(value).split())


def _same(a: str, b: str) -> bool:
    return _canon(a) == _canon(b)


def _same_url(a: str, b: str) -> bool:
    try:
        x, y = urlsplit(a or ""), urlsplit(b or "")
    except ValueError:
        return False
    return (bool(x.hostname) and x.scheme == y.scheme == "https" and (x.hostname or "").lower() == (y.hostname or "").lower()
            and x.port == y.port and x.path.rstrip("/") == y.path.rstrip("/") and x.query == y.query)


def preview_sha(post_id: int, field: str, before: str, after: str, state: str, link: dict | str | None = None) -> str:
    """Что именно видел согласующий: запись, поле, прежнее и новое значение и состояние всей записи на сайте."""
    seen = [post_id, field, before, after, state, *([link] if link else [])]
    return hashlib.sha256(json.dumps(seen, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def _is(st: PostState, edit: SiteEdit, side: str) -> bool:
    """На сайте сейчас прежнее (before) или наше (after) значение поля. У ссылки это весь текст записи, до байта."""
    whole = edit.link or (edit.body if edit.field == TEXT else None)
    if whole is not None:
        return st.content_sha256 == whole[side + "_sha256"]
    return _same(getattr(st, edit.field), edit.before_value if side == "before" else edit.after_value)


def _write(adapter, edit: SiteEdit, st: PostState, back: bool = False) -> PostState:
    """Записать новое значение (back: прежнее). Возвращает запись, как ее показал ответ сайта."""
    until = adapter.deadline_in(CALL_DEADLINE)
    if edit.link is not None:
        return replace(st, content_sha256=adapter.put_link(edit.post_id, edit.link, undo=back, deadline=until))
    if edit.field == TEXT and edit.body is not None:
        put = {"after": edit.body["before_sha256"], "was": edit.body["before"]} if back else {
            "after": edit.body["after_sha256"], "parts": edit.body["parts"]}
        return replace(st, content_sha256=adapter.put_text(edit.post_id, st.content_sha256, deadline=until, **put))
    return adapter.update_post(edit.post_id, edit.field, edit.before_value if back else edit.after_value, deadline=until)


def _snapshot(st: PostState) -> dict:
    return {"status": st.status, "slug": st.slug, "link": st.link, "title": st.title, "excerpt": st.excerpt,
            "content_sha256": st.content_sha256, "categories": list(st.categories), "modified": st.modified,
            "extra": dict(st.extra)}


def _state_sha(st: PostState) -> str:
    """Вся запись одним числом: метка изменения WordPress точна до секунды, вторую правку в ту же секунду она не видит."""
    return hashlib.sha256(json.dumps(_snapshot(st), ensure_ascii=False, sort_keys=True).encode()).hexdigest()


# ---------- журнал, блокировки, служебное ----------

def _event(db: Session, client_id, site_id, edit_id, action: str, outcome: str, *, user_id=None, staff: bool = False,
           **detail) -> None:
    """staff: действие сотрудника Echo AI, оно пишется и в журнал платформы, той же транзакцией."""
    _rows(db, client_id, site_id, user_id)
    role = "admin" if staff else "client" if user_id else "system"
    db.add(SiteEditEvent(client_id=client_id, site_id=site_id, edit_id=edit_id, actor_role=role,
                         actor_user_id=user_id, action=action, outcome=outcome, detail=detail))
    if staff:
        access.audit(db, db.get(AppUser, user_id), "site_edit." + action, edit_id or "", client=str(client_id), **detail)


def _rows(db: Session, client_id, site_id, user_id=None) -> None:
    """Строки, на которые ссылается журнал: человек, клиент, сайт. Вставка сама взяла бы их, но в порядке внешних ключей
    (сайт раньше клиента, человек последним), навстречу сохранению сайта (put_site), и одно из двух действий получало бы
    500. key_share: такие же вставки друг друга не ждут."""
    if user_id is not None:
        db.execute(select(AppUser.id).where(AppUser.id == user_id).with_for_update(read=True, key_share=True))
    db.execute(select(Client.id).where(Client.id == client_id).with_for_update(read=True, key_share=True))
    db.execute(select(Site.id).where(Site.id == site_id).with_for_update(read=True, key_share=True))


def _lock(db: Session, client_id, site_id, user_id=None) -> None:
    """Действия с правками одного сайта идут по одному. Строки берутся раньше замка, как в put_site."""
    _rows(db, client_id, site_id, user_id)
    db.execute(select(func.pg_advisory_xact_lock(LOCK_KEY, func.hashtext(str(site_id)))))


def _sweep(db: Session, site_id) -> None:
    """Устаревшее: предложения старше срока и действия без шагов дольше STALE_SECONDS (служба перезапускалась)."""
    db.execute(update(SiteEdit).where(SiteEdit.site_id == site_id, SiteEdit.status == "proposed",
                                      SiteEdit.expires_at < func.now()).values(status="expired", updated_at=func.now()))
    stale = db.execute(update(SiteEdit).where(
        SiteEdit.site_id == site_id, SiteEdit.status.in_(ACTIVE_STATES),
        SiteEdit.updated_at < func.now() - text("interval '%d seconds'" % STALE_SECONDS))
        .values(status="unknown", error="interrupted", updated_at=func.now()).returning(SiteEdit.id, SiteEdit.client_id))
    for edit_id, client_id in stale.all():
        _event(db, client_id, site_id, edit_id, "interrupted", "error")


def _set(db: Session, client_id, site_id, edit_id, expect: str, **values) -> bool:
    """Условное изменение: только если правка еще в ожидаемом состоянии (позже сменивший состояние не затирается).
    Клиент и сайт раньше правки, как при удалении данных клиента (client_delete)."""
    _rows(db, client_id, site_id)
    values["updated_at"] = func.now()
    n = db.execute(update(SiteEdit).where(SiteEdit.id == edit_id, SiteEdit.status == expect).values(**values)).rowcount
    return n == 1


def site_of(db: Session, client_id) -> Site | None:
    return db.scalar(select(Site).where(Site.client_id == client_id))


def enabled(db: Session, site_id) -> bool:
    row = db.execute(select(SiteEditSetting.enabled, SiteEditSetting.client_id, SiteEditSetting.changed_by)
                     .where(SiteEditSetting.site_id == site_id)).first()
    return row is not None and row.enabled and not client_seat.suspended(db, row.client_id, row.changed_by)


def _access_row(db: Session, client_id, site: Site):
    """Действующий доступ к WordPress текущего сайта клиента (без расшифровки пароля) или None."""
    row = wp_credentials.get(db, client_id)
    if row is None or row.status != "active" or not wp_credentials.same_site(row.site_url, site.url):
        return None
    return row


def _require_wordpress(site: Site | None) -> Site:
    if site is None:
        raise Refused("no_site")
    if site.engine != "wordpress":
        raise Refused("not_wordpress")
    return site


# ---------- разрешение ----------

_BY_OWNER = and_(SiteEdit.publication_id.is_not(None), ~SiteEdit.auto)  # правки, которые согласует владелец


def _still_decides(db: Session, client_id, user_id) -> None:
    """Пока ждали замок, клиенту могли закрыть вход (client_seat.close): его согласия больше нет."""
    if user_id is not None and not client_seat.may_consent(db, client_id, user_id):
        raise Refused("owner_only", 403)


def set_permission(db: Session, *, client_id, site: Site | None, user_id, on: bool, seen: str | None = None) -> None:
    """Включить или выключить функцию. Включить можно только для сайта на WordPress с действующим доступом.
    seen: адрес сайта, который человек видел, когда разрешал; без него или с другим не включаем (Issue #1495).
    Выключение снимает открытые предложения: согласие на них клиент давать больше не может."""
    site = _require_wordpress(site)
    if on and _access_row(db, client_id, site) is None:
        raise Refused("no_access")
    _lock(db, client_id, site.id, user_id)
    if on:  # пока ждали, сохранили другой сайт или отключили доступ: согласие давали не на это
        db.expire_all()
        site = _require_wordpress(site_of(db, client_id))
        _still_decides(db, client_id, user_id)
        if not wp_credentials.same_site(seen, site.url):
            raise Refused("site_changed")
        if _access_row(db, client_id, site) is None:
            raise Refused("no_access")
    setting = db.get(SiteEditSetting, site.id)
    if setting is None:
        setting = SiteEditSetting(site_id=site.id, client_id=client_id, enabled=False)
        db.add(setting)
    changed = bool(setting.enabled) != on
    setting.enabled, setting.changed_by, setting.changed_at = on, user_id, now()
    if changed:
        _event(db, client_id, site.id, None, "permission_on" if on else "permission_off", "ok", user_id=user_id)
    if not on:
        _reject_open(db, client_id, site.id, user_id, "permission_off", _BY_OWNER)
    db.commit()


def _reject_open(db: Session, client_id, site_id, user_id, reason: str, which) -> None:
    for edit_id in db.scalars(update(SiteEdit).where(SiteEdit.site_id == site_id, SiteEdit.status == "proposed", which)
                              .values(status="rejected", error=reason, updated_at=func.now())
                              .returning(SiteEdit.id)).all():
        _event(db, client_id, site_id, edit_id, "rejected", "ok", user_id=user_id, reason=reason)


def _old_off(row: SiteEditSetting | None) -> bool:
    """Правку старых записей выключил человек (или прежний код при смене доступа: он писал то же самое)."""
    return row is not None and row.old_version is None and row.old_at is not None


def _old_by_access(db: Session, site_id) -> bool:
    """Включена вместе с подключением (решение 1639): в плагине на сайте стоит отметка «Разрешить Echo AI исправлять старые
    записи». Ставит ее только администратор сайта, без нее WordPress такую правку не примет."""
    site = db.get(Site, site_id)
    row = _access_row(db, site.client_id, site) if site is not None and site.engine == "wordpress" else None
    return row is not None and row.can_reconcile


def old_enabled(db: Session, site_id) -> bool:
    """Старые записи править можно: так подключен сайт или владелец принял нынешний или прежний текст."""
    row = db.get(SiteEditSetting, site_id, populate_existing=True)
    return not _old_off(row) and (_old_by_access(db, site_id) or row is not None and row.old_version in OLD_VERSIONS)


def old_allowed(db: Session, site_id) -> bool:
    """То же, но принятое кнопкой действует, пока принявший владеет проектом (как page_edit.staff_allowed)."""
    return _old_accepted(db, site_id, OLD_VERSIONS)


def auto_allowed(db: Session, site_id) -> bool:
    """Заголовки слабых записей Echo AI меняет сам, без согласия на каждую правку (page_improve)."""
    return _old_accepted(db, site_id, AUTO_VERSIONS)


def text_allowed(db: Session, site_id) -> bool:
    """Переписать текст старой записи может сотрудник. Прежний текст разрешения обещал его не менять: кто принял такой,
    принимает новый. Отметка в плагине разрешает это, если ее ставили с плагином 1.6.0: об этом скажет сам плагин."""
    return old_allowed(db, site_id) and accepted_text(db, site_id, TEXT_VERSIONS)


def accepted_text(db: Session, site_id, versions: tuple[str, ...]) -> bool:
    """В кабинете приняли один из этих текстов или там не решали вовсе. Принявший прежний текст нового не обещал."""
    row = db.get(SiteEditSetting, site_id, populate_existing=True)
    return row is None or row.old_version in (None, NO_CHOICE, *versions)


def _staff_allowed(field: str):
    if field in RETIRE:
        from echo_api import site_retire  # site_retire -> site_edit: импорт на месте, без цикла

        return site_retire.allowed
    return text_allowed if field == TEXT else old_allowed


def _auto_on(db: Session, site_id) -> bool:
    """Без согласия на каждую правку пишем сейчас. База из копии могла не застать снятое разрешение: пока стоит запрет
    после восстановления, сами на сайт не пишем и ничего не возвращаем (как page_edit._stopped)."""
    return auto_allowed(db, site_id) and not restore_guard.held_readonly(db)


def _old_accepted(db: Session, site_id, versions: tuple[str, ...]) -> bool:
    row = db.get(SiteEditSetting, site_id, populate_existing=True)
    if _old_off(row):
        return False
    return _old_by_access(db, site_id) or (
        row is not None and row.old_version in versions and row.old_by is not None
        and client_seat.may_consent(db, row.client_id, row.old_by))


def set_old_permission(db: Session, *, client_id, site: Site | None, user_id, on: bool, version: str | None = None,
                       seen: str | None = None) -> None:
    """Разрешить или запретить Echo AI править старые записи сайта. version: текст, который человек прочитал,
    seen: адрес сайта рядом с текстом. Выключение снимает предложения; сделанное вернуть можно и после него."""
    site = _require_wordpress(site)
    if on and version != OLD_VERSION:
        raise Refused("consent_outdated")
    _lock(db, client_id, site.id, user_id)
    if on:  # пока ждали, сохранили другой сайт или отключили доступ
        db.expire_all()
        site = _require_wordpress(site_of(db, client_id))
        _still_decides(db, client_id, user_id)
        if not wp_credentials.same_site(seen, site.url):
            raise Refused("site_changed")
        if _access_row(db, client_id, site) is None:
            raise Refused("no_access")
    row = db.get(SiteEditSetting, site.id, populate_existing=True)
    if on:
        if row is None:
            row = SiteEditSetting(site_id=site.id, client_id=client_id, enabled=False)
            db.add(row)
        if not old_allowed(db, site.id):  # уже разрешено: дату не двигаем, по ней действуют согласия
            row.old_version, row.old_by, row.old_at = OLD_VERSION, user_id, now()
            _event(db, client_id, site.id, None, "old_on", "ok", user_id=user_id, version=OLD_VERSION)
        elif not accepted_text(db, site.id, (OLD_VERSION,)):  # новый текст только добавляет права: согласованное раньше идет дальше
            row.old_version, row.old_by = OLD_VERSION, user_id
            _event(db, client_id, site.id, None, "old_on", "ok", user_id=user_id, version=OLD_VERSION)
    else:
        _drop_old(db, client_id, site.id, user_id, "permission_off")
    db.commit()


def _drop_old(db: Session, client_id, site_id, user_id, reason: str) -> None:
    row, off = db.get(SiteEditSetting, site_id, populate_existing=True), reason == "permission_off"
    was = row is not None and row.old_version in OLD_VERSIONS or off and old_enabled(db, site_id)
    if row is None:
        row = SiteEditSetting(site_id=site_id, client_id=client_id, enabled=False)
        db.add(row)
    if not _old_off(row):  # согласованное до этой даты больше не действует, даже если доступ вернут
        row.old_version, row.old_by, row.old_at = None if off else NO_CHOICE, user_id, now()
    if was:
        _event(db, client_id, site_id, None, "old_off", "ok", user_id=user_id, reason=reason)
    _reject_open(db, client_id, site_id, user_id, reason, or_(SiteEdit.publication_id.is_(None), SiteEdit.auto))
    from echo_api import page_improve  # page_improve -> site_edit: импорт на месте, без цикла

    page_improve.drop(db, client_id, site_id, wp=True)


def on_access_changed(db: Session, client_id, user_id, reason: str) -> None:
    """Доступ к WordPress отключили или подключили другой: разрешение на старые записи давали к прежнему. Без commit:
    вызывающий (wp_credentials) сохраняет все одной транзакцией."""
    site = site_of(db, client_id)
    if site is not None:
        _lock(db, client_id, site.id, user_id)
        _drop_old(db, client_id, site.id, user_id, reason)


def _old_still_on(db: Session, edit: SiteEdit) -> bool:
    """Разрешение, при котором правку согласовали, действует без перерыва: включенное заново прежних согласий не возвращает."""
    if not (_auto_on if edit.auto else _staff_allowed(edit.field))(db, edit.site_id):
        return False
    row = db.get(SiteEditSetting, edit.site_id)
    return edit.approved_at is not None and (row is None or row.old_at is None or row.old_at <= edit.approved_at)


def on_site_changed(db: Session, client_id, site: Site, new_url: str, new_engine: str, user_id) -> bool:
    """Сайт клиента в кабинете сменился (другой хост или уже не WordPress): разрешение относилось к прежнему сайту и
    снимается, открытые предложения отклоняются. Новый сайт правится только после нового согласия клиента. Без commit:
    вызывающий сохраняет сайт и снятие в одной транзакции. Возвращает True, если разрешение было включено."""
    if site is None or site.id is None or (wp_credentials.same_site(site.url, new_url)
                                          and not (site.engine == "wordpress" and new_engine != "wordpress")):
        return False
    _lock(db, client_id, site.id, user_id)
    setting = db.get(SiteEditSetting, site.id)
    was_on = bool(setting is not None and setting.enabled)
    if setting is not None and setting.enabled:
        setting.enabled, setting.changed_by, setting.changed_at = False, user_id, now()
        _event(db, client_id, site.id, None, "permission_off", "ok", user_id=user_id, reason="site_changed")
    _drop_old(db, client_id, site.id, user_id, "site_changed")
    _reject_open(db, client_id, site.id, user_id, "site_changed", _BY_OWNER)
    return was_on


def on_login_closed(db: Session, client_id, person_id, user_id) -> None:
    """Клиенту закрыли вход в кабинет, который ведет сотрудник (client_seat): его разрешения снимаются, и новый вход их
    не вернет. Старые записи, разрешенные отметкой в плагине, она разрешает и дальше. Без commit."""
    site = site_of(db, client_id)
    if site is None:
        return
    _lock(db, client_id, site.id)
    setting = db.get(SiteEditSetting, site.id, populate_existing=True)
    if setting is not None and setting.enabled and setting.changed_by == person_id:
        setting.enabled, setting.changed_by, setting.changed_at = False, user_id, now()
        _event(db, client_id, site.id, None, "permission_off", "ok", user_id=user_id, reason="login_closed")
        _reject_open(db, client_id, site.id, user_id, "permission_off", _BY_OWNER)
    if setting is not None and setting.old_version in OLD_VERSIONS and setting.old_by == person_id:
        _drop_old(db, client_id, site.id, user_id, "login_closed")


# ---------- какие записи можно править ----------

def eligible(db: Session, client_id, site: Site) -> list[dict]:
    """Записи сайта, опубликованные нами: строка publication этого клиента, канал site, опубликовано, номер записи
    числовой, площадка совпадает с текущей установкой WordPress клиента."""
    row = _access_row(db, client_id, site)
    if row is None:
        return []
    target = fit_target(wordpress_target(row.site_url))
    rows = db.execute(
        select(Publication, Article.title).join(Article, Article.id == Publication.article_id)
        .where(Publication.client_id == client_id, Publication.channel == "site", Publication.status == "published",
               Publication.target == target, Publication.url.is_not(None), Publication.external_id.op("~")(_POST_ID_RE))
        .order_by(Publication.published_at.desc().nulls_last()).limit(ELIGIBLE_LIMIT)).all()
    return [{"publication_id": str(p.id), "post_id": int(p.external_id), "url": p.url, "article_title": title}
            for p, title in rows]


def _eligible_pub(db: Session, client_id, site: Site, publication_id) -> Publication:
    try:
        pid = uuid.UUID(str(publication_id))
    except ValueError:
        raise Refused("not_found", 404) from None
    row = _access_row(db, client_id, site)
    if row is None:
        raise Refused("no_access")
    pub = db.scalar(select(Publication).where(Publication.id == pid, Publication.client_id == client_id,
                                              Publication.channel == "site"))
    if pub is None:
        raise Refused("not_found", 404)
    if (pub.status != "published" or not pub.url or not (pub.external_id or "").isascii()
            or not re.match(_POST_ID_RE, pub.external_id or "") or pub.target != fit_target(wordpress_target(row.site_url))):
        raise Refused("not_eligible")
    return pub


def _ownership(pub: Publication, st: PostState) -> str | None:
    """Код отказа, если запись сейчас не та, что мы публиковали; None: наша."""
    if st.post_id != int(pub.external_id) or st.type != "post":
        return "not_ours"
    if st.status != "publish":
        return "not_published"
    if not st.has_marker or not _same_url(st.link, pub.url):
        return "not_ours"
    return None


def _drift(db: Session, edit: SiteEdit, st: PostState) -> str | None:
    """Код отказа, если запись правки сейчас не та, о которой договаривались; None: та же."""
    if edit.publication_id is not None:
        return _ownership(db.get(Publication, edit.publication_id), st)
    return _old_unfit(st) or (None if st.post_id == edit.post_id and st.link == edit.post_url else "address_changed")


def _old_unfit(st: PostState) -> str | None:
    if st.type != "post":
        return "not_a_post"
    if st.status != "publish":
        return "not_published"
    return "protected" if st.extra.get("password") else None


def _host(url: str) -> tuple:
    x = urlsplit(url)
    host = x.hostname or ""
    try:
        host = ascii_domain(host)  # сайт.рф и xn--... один и тот же сайт
    except ValueError:
        pass  # IP тестового стенда: сравнится как есть
    return host.removeprefix("www."), None if x.port in (80, 443) else x.port


def _path(url: str) -> str:
    return unquote(urlsplit(url).path).rstrip("/")  # адрес из строки браузера бывает и кириллицей, и в процентах


_AD_MARK = re.compile(r"(utm_\w+|yclid|ysclid|gclid|gbraid|wbraid|fbclid|srsltid|_openstat)$")


def _old_address(site: Site, raw) -> tuple[str, str]:
    """(адрес страницы, slug для поиска) из того, что вставил человек. Метки рекламы и якорь отбрасываем; другой параметр
    может вести на перевод или запись по номеру, поэтому это отказ, а не догадка."""
    url = raw.strip() if isinstance(raw, str) else ""
    if not url or len(url) > 1000 or any(unicodedata.category(ch) in _BAD_CHARS or ch.isspace() for ch in url):
        raise Refused("bad_url", 422)
    url = url if "://" in url else "https://" + url
    try:
        same = urlsplit(url).scheme in ("http", "https") and _host(url) == _host(site.url)
        path = _path(url)
        extra = [k for k, _ in parse_qsl(urlsplit(url).query, keep_blank_values=True) if not _AD_MARK.match(k)]
    except ValueError:
        raise Refused("bad_url", 422) from None
    if not same:
        raise Refused("foreign_site")
    if extra:
        raise Refused("query_address")
    slug = re.sub(r"\.(html?|php)$", "", path.rsplit("/", 1)[-1])
    if not slug:
        raise Refused("not_a_post")
    return url, slug


def _link_target(site: Site, raw) -> tuple[str, str]:
    """Куда ведет ссылка: страница или запись этого же сайта. Отказы те же, что у адреса записи, со своими кодами."""
    try:
        return _old_address(site, raw)
    except Refused as e:
        code = {"bad_url": "bad_target", "foreign_site": "target_foreign", "query_address": "target_query",
                "not_a_post": "target_home"}[e.code]
        raise Refused(code, e.status) from None


def _mark_off(adapter, until) -> str | None:
    """Отметку «старые записи» могли снять на сайте. Чужую запись без нее не пустит сам WordPress, а нашу пустит, поэтому
    перед правкой нашей без человека спрашиваем права. Код отказа или None; EditError: сайт не ответил понятно."""
    may = adapter.check_access(deadline=until)
    if may.problem:
        raise EditError(may.problem)
    return None if may.can_reconcile else "no_right"


def _find_old(db: Session, client_id, site: Site, adapter, url: str, slug: str, text: bool = False,
              ours: bool = False) -> PostState:
    """Старая запись по адресу. Адрес сверяем целиком: slug совпадает и у перевода, и у записи из другой рубрики.
    ours: подойдет и статья Echo AI этого клиента (page_improve)."""
    until = adapter.deadline_in(CALL_DEADLINE)  # один срок на все три запроса: человек ждет ответа
    found = adapter.find_posts(slug, deadline=until)
    if len(found) > 1:
        raise Refused("ambiguous")
    if not found or _host(found[0][1]) != _host(url) or _path(found[0][1]) != _path(url) or urlsplit(found[0][1]).query:
        raise Refused("post_not_found")
    post_id = found[0][0]
    row = _access_row(db, client_id, site)
    if row is None:
        raise Refused("no_access")
    if len(found[0][1]) > 1000:  # адрес хранится целиком, такой в базу не ляжет
        raise Refused("bad_url", 422)
    target = wordpress_target(row.site_url).removeprefix("wordpress:").removeprefix("www.")
    owners = set(db.scalars(select(Publication.client_id).where(  # с www и без: один сайт
        Publication.channel == "site", Publication.external_id == str(post_id),
        Publication.target.in_([fit_target("wordpress:" + www + target) for www in ("", "www.")]))))
    mine = ours and owners == {client_id}
    if owners and not mine:
        raise Refused("our_post" if owners == {client_id} else "other_project")
    if _retired(db, site.id, post_id):
        raise Refused("retired")
    try:
        st = adapter.read_post(post_id, deadline=until, text=text)
    except EditError as e:
        if e.code == "forbidden":  # чужие записи этому доступу закрыты: клиент не ставил отметку в плагине
            raise Refused("no_right") from None
        raise
    if st.link != found[0][1]:
        raise Refused("post_not_found")
    code = _old_unfit(st)
    if code:
        raise Refused(code)
    if st.has_marker and not mine:  # выпустил Echo AI, а публикации уже нет (перенос, другой проект): это не старая запись клиента
        raise Refused("our_post")
    if mine and (code := _mark_off(adapter, until)):
        raise Refused(code)
    if (ours or not text) and not adapter.keeps_text(deadline=until):  # о ссылке плагин спросит _find_link
        raise Refused("plugin_needed")
    return st


def _retired(db: Session, site_id, post_id: int) -> bool:
    """Адрес статьи ведет на другую: править ее незачем, посетитель ее не видит."""
    return db.scalar(select(SiteEdit.id).where(SiteEdit.site_id == site_id, SiteEdit.post_id == post_id, SiteEdit.field == MERGE,
                                               SiteEdit.status.in_(("verified", "unknown"))).limit(1)) is not None


def _still_there(db: Session, edit: SiteEdit, goal: str | None) -> None:
    """Пока предложение ждало согласия, саму статью или цель ссылки могли объединить с другой или убрать в корзину.
    Ушедшее раньше предложения не смотрим: предпросмотр читал сайт, статью мог вернуть сам владелец."""
    from echo_api import site_retire  # site_retire -> site_edit: импорт на месте, без цикла

    if _retired(db, edit.site_id, edit.post_id):
        raise Refused("retired")
    left = db.scalars(select(SiteEdit.post_url).where(
        SiteEdit.site_id == edit.site_id, SiteEdit.field.in_(RETIRE), SiteEdit.status.in_(site_retire.GONE),
        SiteEdit.applying_at > edit.created_at))
    if goal and page_links.page_id(goal) in {page_links.page_id(url) for url in left}:
        raise Refused("target_retired")


def find_target(adapter, target: str, slug: str) -> tuple[str, str, bool, int]:
    """Опубликованная запись или страница этого сайта с адресом target: (адрес, заголовок, под паролем, номер)."""
    until = adapter.deadline_in(CALL_DEADLINE)
    found = {row[0]: row for row in adapter.find_page(slug, deadline=until)
             if _host(row[0]) == _host(target) and _path(row[0]) == _path(target) and not urlsplit(row[0]).query}
    if len(found) != 1:
        raise Refused("ambiguous_target" if found else "target_not_found")
    return next(iter(found.values()))


def _own_pub(db: Session, client_id, st: PostState) -> Publication | None:
    """Публикация этого клиента, которой сделана запись. Refused, если запись уже не та, что мы публиковали."""
    pub = db.scalar(select(Publication).where(
        Publication.client_id == client_id, Publication.channel == "site", Publication.external_id == str(st.post_id),
        Publication.status == "published", Publication.url.is_not(None)).limit(1)) if st.has_marker else None
    code = _ownership(pub, st) if pub is not None else "not_ours" if st.has_marker else None
    if code:
        raise Refused(code)
    return pub


def _find_link(db: Session, client_id, site: Site, adapter, st: PostState, target: str, slug: str) -> tuple[str, str, dict]:
    """Место для ссылки со старой записи st на страницу target: (было, станет, ссылка)."""
    until = adapter.deadline_in(CALL_DEADLINE)
    able = adapter.link_state(st.post_id, deadline=until)
    if able is None:
        raise Refused("plugin_old")
    if able["builder"]:
        raise Refused("builder")
    if able["content_sha256"] != st.content_sha256:  # запись меняют прямо сейчас, или текст не доходит до нас как есть
        raise Refused("text_unclear")
    url, title, closed, number = find_target(adapter, target, slug)
    if closed:
        raise Refused("target_protected")
    if _retired(db, site.id, number):
        raise Refused("target_retired")
    title = page_links.clean(wp_links.shown(title))
    if wp_links.has(st.content, url, st.link) or wp_links.has(st.rendered, url, st.link):
        raise Refused("already_linked")
    refused = {(e["style"], e["words"], e["before"]) for e in db.scalars(select(SiteEdit.link).where(
        SiteEdit.site_id == site.id, SiteEdit.client_id == client_id, SiteEdit.post_id == st.post_id, SiteEdit.field == LINK,
        or_(and_(SiteEdit.status == "rejected", SiteEdit.error == "staff"),  # от места отказался сотрудник или плагин
            and_(SiteEdit.status == "failed", SiteEdit.error == "write_refused")))) if e["url"] == url}
    try:
        places = wp_links.places(st.content, title)
        words = wp_links.page_words(st.rendered)
        shown = [p for p in places if wp_links.in_page(p.para, words)]
        fresh = [p for p in shown if (p.style, p.words, p.before) not in refused]
        for place in fresh:
            try:
                after = wp_links.add(st.content, place, url)
            except PageFileError as e:
                if e.code == "bad_place":
                    continue
                raise
            link = {"url": url, "title": title[:500], "style": place.style, "words": place.words,
                    "at": len(st.content[:place.at].encode()), "before": place.before, "after": place.after,
                    "before_sha256": st.content_sha256, "after_sha256": wp_links.sha(after)}
            old = place.before + place.words + place.after if place.style == wp_links.WRAP else place.before
            new = old if place.style == wp_links.WRAP else page_links.LEAD + place.words + place.after
            return old, new, link
    except PageFileError as e:
        raise Refused(e.code) from None
    raise Refused("no_more_places" if shown and not fresh else "text_not_used" if places and not shown else "no_place")


def _text_ready(adapter, st: PostState) -> None:
    """Плагин на сайте возьмется заменить текст записи st, и посетитель видит именно этот текст. Иначе Refused."""
    able = adapter.link_state(st.post_id, deadline=adapter.deadline_in(CALL_DEADLINE))
    code = _text_unable(able)
    if code:
        raise Refused(code)
    if able["content_sha256"] != st.content_sha256:
        raise Refused("text_unclear")
    try:
        wp_text.check(st.content, wp_text.parts(st.content))
        if not wp_text.visible(st.content, st.rendered):
            raise Refused("text_not_used")
    except PageFileError as e:
        raise Refused(e.code) from None


def _text_unable(able: dict | None) -> str | None:
    if able is None or able["rewrite"] is None:
        return "text_plugin_old"
    return "text_off" if not able["rewrite"] else "builder" if able["builder"] else None


def _new_text(st: PostState, draft: str) -> dict:
    """Новый текст записи (SiteEdit.body) из того, что написал сотрудник."""
    clean = "".join(ch if ch in "\t\n\r" or unicodedata.category(ch) not in _BAD_CHARS else "\n" if ch in "\u2028\u2029" else ""
                    for ch in draft)  # невидимые знаки приходят с текстом из редакторов
    try:
        new = wp_text.rewrite(st.content, clean)
    except PageFileError as e:
        raise Refused(e.code, 422 if e.code.startswith(("draft_", "insert_")) else 409) from None
    return {"before": st.content, "after": new.after, "before_sha256": st.content_sha256,
            "after_sha256": wp_links.sha(new.after), "parts": new.parts, "dropped": new.dropped, "moved": new.moved}


def _not_control(db: Session, client_id, url: str) -> None:
    """Страницу контрольной группы проверки ссылок не правим, и ссылку на нее не ставим (docs/PAGE-TRIALS.md)."""
    if page_trials.is_control(db, client_id, url):
        raise Refused("trial_control")


def _site_error(e: EditError) -> Refused:
    return Refused("site_error", 502, reason=e.code)


# ---------- предложение (предпросмотр) ----------

def _old_page(db: Session, client_id, site: Site, url) -> tuple[str, str]:
    """Адрес и slug старой записи, которую можно трогать, и доступ к сайту есть."""
    address, slug = _old_address(site, url)
    _not_control(db, client_id, address)
    if _access_row(db, client_id, site) is None:
        raise Refused("no_access")
    return address, slug


def read_text(db: Session, *, client_id, site: Site | None, url, editor) -> dict:
    """Прежний текст старой записи, с которого сотрудник начинает новый. Ничего не меняет, идет в часовой предел чтений."""
    site = _require_wordpress(site)
    _require_paid_edit(db, client_id)
    if not text_allowed(db, site.id):
        raise Refused(_text_off(db, site.id))
    address, slug = _old_page(db, client_id, site, url)
    db.commit()

    def read(a):
        st = _find_old(db, client_id, site, a, address, slug, text=True)
        _text_ready(a, st)
        return st

    with _reader(site.id):
        _proposal_limits(db, site.id)
        try:
            st = _read(db, client_id, editor, read)
        finally:
            _note_read(db, client_id, site.id)
    return {"url": st.link, "title": html.unescape(st.title), "words": wp_text.words(st.content),
            "blocks": wp_text.outline(st.content), "draft": wp_text.draft(st.content, st.link),
            "inserts": wp_text.inserts(st.content),
            "min": wp_text.TEXT_MIN, "max": wp_text.TEXT_MAX}


def _text_off(db: Session, site_id) -> str:
    return "text_permission" if old_allowed(db, site_id) else "permission_off"


def propose(db: Session, *, client_id, site: Site | None, user_id, publication_id=None, field: str, value,
            basis: str = "manual", editor, url=None, auto: bool = False, version: str | None = None) -> SiteEdit:
    """Прочитать запись и сохранить предложение «было / станет». Сайт только читаем, ничего не меняется.
    url вместо publication_id: старая запись по адресу, предлагает сотрудник Echo AI. Поле link: value это адрес страницы,
    куда поставить ссылку; место выбирает сервер, отклоненное сотрудником второй раз не предлагает. auto: предлагает
    page_improve, version: состояние записи, для которого писали заголовок (improve_wp.read)."""
    site = _require_wordpress(site)
    _require_paid_edit(db, client_id)
    old = url is not None
    if old and field in RETIRE:
        from echo_api import site_retire

        return site_retire.propose(db, client_id=client_id, site=site, user_id=user_id, url=url, field=field, value=value,
                                   editor=editor)
    linking, writing = old and field == LINK, old and field == TEXT
    if field not in EDIT_FIELDS and not linking and not writing:
        raise Refused("bad_value", 422)
    new = "" if linking or writing else normalize_value(field, value)
    basis = basis if isinstance(basis, str) and BASIS_RE.match(basis) and (basis == "manual" or basis in EDIT_ITEMS) else "manual"
    allowed = _auto_on if auto else _staff_allowed(field) if old else enabled
    if not allowed(db, site.id):
        raise Refused(_text_off(db, site.id) if writing else "permission_off")
    pub = None
    if old:
        address, slug = _old_page(db, client_id, site, url)
        if linking:
            target, target_slug = _link_target(site, value)
            if _path(target) == _path(address):
                raise Refused("same_page", 422)
            _not_control(db, client_id, target)
    else:
        pub = _eligible_pub(db, client_id, site, publication_id)
    _lock(db, client_id, site.id)
    _sweep(db, site.id)
    db.commit()
    read_id, link, body, before = None, None, None, ""
    with _reader(site.id):
        _proposal_limits(db, site.id)
        try:
            if linking:
                def both(a):
                    st = _find_old(db, client_id, site, a, address, slug, text=True)
                    return st, _find_link(db, client_id, site, a, st, target, target_slug)
                st, (before, new, link) = _read(db, client_id, editor, both)
            elif writing:
                def whole(a):
                    st = _find_old(db, client_id, site, a, address, slug, text=True)
                    _text_ready(a, st)
                    return st
                st = _read(db, client_id, editor, whole)
            elif pub is None:
                st = _read(db, client_id, editor, lambda a: _find_old(db, client_id, site, a, address, slug, ours=auto))
            else:
                post_id = int(pub.external_id)
                st = _read(db, client_id, editor, lambda a: a.read_post(post_id, deadline=a.deadline_in(CALL_DEADLINE)))
        finally:
            read_id = _note_read(db, client_id, site.id)  # каждое чтение сайта идет в часовой предел, даже без предложения
    if auto:
        pub = _own_pub(db, client_id, st)
        if _state_sha(st)[:40] != version:
            raise Refused("stale")
    elif pub is not None:
        code = _ownership(pub, st)
        if code:
            raise Refused(code)
    if writing:
        body = _new_text(st, value)
        before, new = ("%s текст, слов: %d" % (name, wp_text.words(body[side]))
                       for name, side in (("Прежний", "before"), ("Новый", "after")))
        if body["before_sha256"] == body["after_sha256"]:
            raise Refused("no_change")
    elif not linking:
        before = st.title if field == "title" else st.excerpt
        if _same(before, new):
            raise Refused("no_change")
    if old and field in EDIT_FIELDS and "<" in before:  # при возврате WordPress вычистил бы разметку «Автору», прежнее пропало бы насовсем
        raise Refused("has_markup")
    _lock(db, client_id, site.id, user_id)
    if not allowed(db, site.id):  # выключили, пока читали сайт
        db.rollback()
        raise Refused("permission_off")
    return save_proposal(db, site, st, user_id=user_id, field=field, before=before, after=new, read_id=read_id, pub=pub,
                         seen=body["after_sha256"] if body else link, basis=basis, auto=auto, old=old, link=link, body=body)


def save_proposal(db: Session, site: Site, st: PostState, *, user_id, field: str, before: str, after: str, read_id,
                  seen=None, pub: Publication | None = None, basis: str = "manual", auto: bool = False, old: bool = True,
                  **parts) -> SiteEdit:
    """Сохранить предложение, пока держим замок сайта. seen: что еще, кроме значений и записи, видел согласующий."""
    client_id = site.client_id
    try:
        _proposal_limits(db, site.id, read_id)  # пределы еще раз под блокировкой: параллельные предложения не проходят сверх них
    except Refused:
        db.rollback()
        raise
    state = _state_sha(st)
    edit = SiteEdit(client_id=client_id, site_id=site.id, publication_id=pub.id if pub is not None else None,
                    post_id=st.post_id, post_url=pub.url[:1000] if pub is not None else st.link,
                    field=field, before_value=before, after_value=after, before_modified=st.modified, before_state=state,
                    before_sha=preview_sha(st.post_id, field, before, after, state, seen), **parts, basis=basis, auto=auto,
                    status="proposed",
                    proposed_by=user_id, expires_at=now() + PROPOSAL_TTL)
    db.add(edit)
    try:
        db.flush()
    except IntegrityError:  # уже есть открытое предложение на эту запись и поле
        db.rollback()
        raise Refused("already_proposed") from None
    _event(db, client_id, site.id, edit.id, "proposed", "ok", user_id=user_id, staff=old and not auto, field=field,
           post_id=st.post_id, basis=basis, **({"auto": True} if auto else {}))
    db.commit()
    return edit


def _note_read(db: Session, client_id, site_id) -> int:
    """Отметка о чтении сайта запросом предложения (в журнал выдачи не попадает): по ним считается часовой предел."""
    db.rollback()  # чтение могло оборваться посреди транзакции
    _rows(db, client_id, site_id)
    ev = SiteEditEvent(client_id=client_id, site_id=site_id, edit_id=None, actor_role="system", action="proposal_read",
                       outcome="sent", detail={})
    db.add(ev)
    db.commit()
    return ev.id


def _proposal_limits(db: Session, site_id, before_id: int | None = None) -> None:
    """Предел чтений сайта предложениями в час (читает каждое предложение, в том числе без итога) и открытых предложений.
    before_id: считать только чтения раньше этого (перепроверка под блокировкой: k-е чтение за час проходит, если k не
    больше предела)."""
    q = select(func.count()).select_from(SiteEditEvent).where(
        SiteEditEvent.site_id == site_id, SiteEditEvent.action == "proposal_read", SiteEditEvent.at > now() - timedelta(hours=1))
    if before_id is not None:
        q = q.where(SiteEditEvent.id < before_id)
    hour = db.scalar(q) or 0
    if hour >= MAX_PROPOSALS_PER_HOUR:
        raise Refused("rate_limited", 429, retry_after=600)
    if db.scalar(select(func.count()).select_from(SiteEdit).where(SiteEdit.site_id == site_id,
                                                                  SiteEdit.status == "proposed")) >= MAX_OPEN:
        raise Refused("too_many_open")


def _read(db: Session, client_id, editor, read):
    adapter = editor.open(db, client_id)
    try:
        return read(adapter)
    except EditError as e:
        raise _site_error(e) from None
    finally:
        adapter.close()


def _own_edit(db: Session, client_id, site: Site | None, edit_id, *, staff: bool = False, own: bool = False) -> SiteEdit:
    """Правка этого клиента, строка заблокирована. staff: сотрудник Echo AI, ему доступны только старые записи; own:
    решает владелец (согласие, отказ), только правки записей Echo AI. Вернуть прежнее владелец может в любой."""
    site = _require_wordpress(site)
    try:
        eid = uuid.UUID(str(edit_id))
    except ValueError:
        raise Refused("not_found", 404) from None
    edit = db.scalar(select(SiteEdit).where(SiteEdit.id == eid, SiteEdit.client_id == client_id, SiteEdit.site_id == site.id)
                     .with_for_update().execution_options(populate_existing=True))
    if edit is None or (staff and edit.publication_id is not None) or (own and not staff and edit.publication_id is None):
        db.rollback()
        raise Refused("not_found", 404)
    return edit


def reject(db: Session, *, client_id, site: Site | None, user_id, edit_id, staff: bool = False,
           auto: bool = False) -> SiteEdit:
    _lock(db, client_id, _require_wordpress(site).id, user_id)
    edit = _own_edit(db, client_id, site, edit_id, staff=staff, own=not auto)
    if edit.status != "proposed" or edit.auto != auto:
        raise Refused("not_proposed")
    reason = "withdrawn" if auto else "staff" if staff else "client"
    edit.status, edit.error, edit.updated_at = "rejected", reason, now()
    _event(db, client_id, site.id, edit.id, "rejected", "ok", user_id=user_id, staff=staff, reason=reason)
    db.commit()
    return edit


# ---------- согласие и запись ----------

def approve(db: Session, *, client_id, site: Site | None, user_id, edit_id, sha, editor, runner,
            staff: bool = False, auto: bool = False, confirm: bool = False) -> SiteEdit:
    """Согласие владельца (для старых записей сотрудника): занять действие (все проверки под блокировкой сайта) и отдать
    запись потоку. auto: свою правку отправляет page_improve, человек ее не согласует, а он не согласует чужую.
    confirm: отдельное подтверждение, без него запись в корзину не уходит."""
    _require_wordpress(site)
    if not _job_slots.acquire(blocking=False):
        raise Refused("busy", 503, retry_after=30)
    try:
        edit = _claim_apply(db, client_id, site, user_id, edit_id, sha, staff, auto, confirm)
    except BaseException:
        _job_slots.release()
        raise
    number = edit.id  # потоку только значения: edit живет в сеансе запроса, а маршрут сразу перечитывает его
    try:
        runner.submit(lambda: run_apply(number, editor))
    except Exception:  # noqa: BLE001 - пул не принял работу: слот освобождается, запись на сайт не начиналась
        _job_slots.release()
        db.rollback()
        _set(db, client_id, site.id, edit.id, "applying", status="failed", error="not_started")
        _event(db, client_id, site.id, edit.id, "approved", "error", reason="not_started")
        db.commit()
    return edit


def _claim_apply(db: Session, client_id, site: Site, user_id, edit_id, sha, staff: bool, auto: bool, confirm: bool) -> SiteEdit:
    _require_paid_edit(db, client_id)
    _lock(db, client_id, site.id, user_id)
    _sweep(db, site.id)
    edit = _own_edit(db, client_id, site, edit_id, staff=staff, own=not auto)
    if edit.auto != auto:
        db.rollback()
        raise Refused("not_proposed")
    if edit.status == "expired":
        db.commit()  # метка устаревшего предложения сохраняется
        raise Refused("expired")
    if edit.status != "proposed":
        db.rollback()
        raise Refused("not_proposed")
    if not isinstance(sha, str) or sha != edit.before_sha:
        db.rollback()
        raise Refused("preview_changed")
    if edit.field == TRASH and confirm is not True:
        db.rollback()
        raise Refused("confirm_needed", 422)
    if not (_auto_on if auto else _staff_allowed(edit.field) if staff else enabled)(db, site.id):
        db.rollback()
        raise Refused("permission_off")
    if _access_row(db, client_id, site) is None:
        db.rollback()
        raise Refused("no_access")
    if staff or auto:  # проверку ссылок могли начать после предпросмотра
        try:
            goal = (edit.link or edit.retire or {}).get("url")
            for url in (edit.post_url, *([goal] if goal else [])):
                _not_control(db, client_id, url)
            _still_there(db, edit, goal)
        except Refused:
            db.rollback()
            raise
    if db.scalar(select(SiteEdit.id).where(SiteEdit.site_id == site.id, SiteEdit.status.in_(ACTIVE_STATES)).limit(1)):
        db.rollback()
        raise Refused("in_progress")
    used = db.scalar(select(func.count()).select_from(SiteEdit).where(
        SiteEdit.site_id == site.id, SiteEdit.applying_at > func.now() - text("interval '24 hours'")))
    if used >= MAX_PER_DAY:
        _event(db, client_id, site.id, edit.id, "limit", "refused", user_id=user_id, staff=staff, limit=MAX_PER_DAY)
        db.commit()
        raise Refused("daily_limit", 429, retry_after=3600)
    edit.status, edit.phase, edit.error = "applying", "apply", None
    edit.approved_by, edit.approved_at, edit.applying_at, edit.updated_at = user_id, now(), now(), now()
    _event(db, client_id, site.id, edit.id, "approved", "ok", user_id=user_id, staff=staff, field=edit.field,
           post_id=edit.post_id)
    try:
        db.commit()
    except IntegrityError:  # второе действие на этот сайт опередило
        db.rollback()
        raise Refused("in_progress") from None
    return edit


def run_apply(edit_id, editor) -> None:
    """Запись на сайт (поток). Не бросает исключений: любой сбой превращается в понятное состояние. Слот освобождается здесь."""
    try:
        with session_factory()() as db:
            _guard(db, edit_id, "applying", lambda: _apply(db, edit_id, editor))
    finally:
        _job_slots.release()


def _guard(db: Session, edit_id, expect: str, fn, refused: str = "failed") -> None:
    """refused: состояние, когда отказали до обращения к сайту."""
    try:
        fn()
    except Refused as e:
        db.rollback()
        _finish(db, edit_id, expect, refused, e.code, "refused")
    except Exception as e:  # noqa: BLE001 - причину в ответ не отдаем: исход неизвестен, решает сверка кнопкой
        log.warning("правка сайта: сбой (%s)", type(e).__name__)
        try:
            db.rollback()
            _finish(db, edit_id, expect, "unknown", "internal", "error")
        except Exception:  # noqa: BLE001 - последняя страховка: STALE_SECONDS переведет в unknown
            log.warning("правка сайта: состояние не записано (%s)", type(sys.exc_info()[1]).__name__)


def _finish(db: Session, edit_id, expect: str, status: str, error: str | None, outcome: str, action: str | None = None,
            **values) -> None:
    edit = db.get(SiteEdit, edit_id)
    if edit is None or not _set(db, edit.client_id, edit.site_id, edit_id, expect, status=status, error=error, **values):
        db.rollback()
        return
    _event(db, edit.client_id, edit.site_id, edit.id, action or ("verify" if status == "verified" else "finish"), outcome,
           status=status, error=error)
    db.commit()


def _step(db: Session, edit: SiteEdit, expect: str, action: str, outcome: str, **detail) -> None:
    """Шаг действия: отметка в журнале и обновление updated_at (признак «не оборвано»)."""
    _set(db, edit.client_id, edit.site_id, edit.id, expect, error=edit.error)
    _event(db, edit.client_id, edit.site_id, edit.id, action, outcome, **detail)
    db.commit()


def _verdict(snap: dict, st: PostState, edit: SiteEdit) -> str:
    """ok: поле стало согласованным, остальное прежнее; unchanged: поле прежнее; mismatch: иное или тронуто лишнее."""
    rest_same = ((st.has_marker or edit.publication_id is None) and st.status == snap["status"] and st.slug == snap["slug"] and st.link == snap["link"]
                 and (edit.field in (LINK, TEXT) or st.content_sha256 == snap["content_sha256"]) and list(st.categories) == snap["categories"]
                 and dict(st.extra) == snap.get("extra", dict(st.extra))
                 and all(_same(getattr(st, name), snap[name]) for name in EDIT_FIELDS if name != edit.field))
    if rest_same and _is(st, edit, "after"):
        return "ok" if _shown(st, edit) else "mismatch"  # в записи правка есть, а WordPress ее на странице не показывает
    if rest_same and _is(st, edit, "before"):
        return "unchanged"
    return "mismatch"


def _shown(st: PostState, edit: SiteEdit) -> bool:
    if edit.link is not None:
        return wp_links.has(st.rendered, edit.link["url"], st.link)
    return edit.field != TEXT or edit.body is None or wp_text.visible(edit.body["after"], st.rendered)


def _would_cut(edit: SiteEdit, adapter) -> str | None:
    """Старая запись: плагин на месте и текст не пострадает. Ссылку ставит сам плагин. Спрашиваем до чтения записи: между сверкой с предпросмотром и
    записью других запросов к сайту быть не должно. Код отказа или None."""
    if edit.publication_id is not None and not edit.auto:
        return None
    try:
        if edit.link is not None:
            able = adapter.link_state(edit.post_id, deadline=adapter.deadline_in(CALL_DEADLINE))
            return "plugin_old" if able is None else "builder" if able["builder"] and edit.phase == "apply" else None
        if edit.field == TEXT:
            code = _text_unable(adapter.link_state(edit.post_id, deadline=adapter.deadline_in(CALL_DEADLINE)))
            return None if code == "builder" and edit.phase != "apply" else code
        if not adapter.keeps_text(deadline=adapter.deadline_in(CALL_DEADLINE)):
            return "plugin_needed"
        ours = edit.publication_id is not None and edit.phase == "apply"
        return _mark_off(adapter, adapter.deadline_in(CALL_DEADLINE)) if ours else None
    except EditError as e:
        return "read_" + e.code


def _apply(db: Session, edit_id, editor) -> None:
    edit = db.get(SiteEdit, edit_id)
    if edit is None or edit.status != "applying":
        return
    _require_paid_edit(db, edit.client_id)
    adapter = editor.open(db, edit.client_id)  # Refused: no_access, reconnect_needed
    try:
        _step(db, edit, "applying", "read_before", "sent", post_id=edit.post_id)
        if edit.field in RETIRE:
            from echo_api import site_retire

            return site_retire.apply(db, edit, adapter, editor)
        code = _would_cut(edit, adapter)
        if code:
            return _finish(db, edit_id, "applying", "failed", code, "refused", "read_before")
        try:
            st = adapter.read_post(edit.post_id, deadline=adapter.deadline_in(CALL_DEADLINE))
        except EditError as e:
            return _finish(db, edit_id, "applying", "failed", "read_" + e.code, "error", "read_before")
        code = _drift(db, edit, st)
        if code:
            return _finish(db, edit_id, "applying", "failed", code, "refused", "read_before")
        if (not _is(st, edit, "before") or st.modified != edit.before_modified
                or edit.before_state not in (None, _state_sha(st))):  # None: предложено до этой колонки
            return _finish(db, edit_id, "applying", "stale", "changed_on_site", "refused", "read_before")
        code = may_write(db, edit)
        if code:
            return _finish(db, edit_id, "applying", "failed", code, "refused", "read_before")
        snap = _snapshot(st)
        if not note_write(db, edit, snap):
            return db.rollback()
        write_error, written = None, None
        try:
            written = _write(adapter, edit, st)
        except EditError as e:
            if e.code == "conflict":  # текст изменили между чтением и записью, плагин это увидел
                return _finish(db, edit_id, "applying", "stale", "changed_on_site", "refused", "write")
            if not e.sent:  # запрос не принят: сайт не менялся
                return _finish(db, edit_id, "applying", "failed", "write_" + e.code, "error", "write")
            write_error = e.code
        try:
            after = adapter.read_post(edit.post_id, deadline=adapter.deadline_in(CALL_DEADLINE), text=edit.field in (LINK, TEXT))
        except EditError as e:
            return _finish(db, edit_id, "applying", "unknown", "verify_" + e.code, "error", "verify")
        verdict = _verdict(snap, after, edit)
        if verdict == "ok":
            return _finish(db, edit_id, "applying", "verified", write_error and "reply_lost", "ok", "verify",
                           verified_at=now())
        if verdict == "unchanged":
            if write_error is not None:
                # ответ на запись потерян или это ошибка сайта: запрос мог дойти и лечь на сайт позже проверочного чтения,
                # «не вышло» не утверждаем
                return _finish(db, edit_id, "applying", "unknown",
                               "reply_unconfirmed" if write_error == "no_reply" else "reply_error", "error", "verify")
            if written is not None and _is(written, edit, "after"):
                # сайт в ответе на запись показал новое значение, а чтение отдало прежнее (кеш): исход неясен, не «не вышло»
                return _finish(db, edit_id, "applying", "unknown", "read_stale", "error", "verify")
            return _finish(db, edit_id, "applying", "failed", "not_applied", "error", "verify")
        _undo(db, edit, adapter, after, written)
    finally:
        adapter.close()


def may_write(db: Session, edit: SiteEdit) -> str | None:
    """Последняя проверка перед записью: код отказа или None. Замок сайта остается до note_write."""
    # Повтор после чтения: оплата могла измениться между согласованием и внешней записью.
    _require_paid_edit(db, edit.client_id)
    _lock(db, edit.client_id, edit.site_id)  # разрешение снимают под тем же замком: снятое до отметки о записи ее не пустит
    if not (enabled(db, edit.site_id) if edit.publication_id is not None and not edit.auto else _old_still_on(db, edit)):
        return "permission_off"
    return "restore_hold" if _restored(db) else None  # запрет включили, пока согласованная правка ждала замок сайта


def note_write(db: Session, edit: SiteEdit, snap: dict) -> bool:
    """Прежнее состояние сохранено до записи: оборвавшееся действие можно сверить и откатить."""
    if not _set(db, edit.client_id, edit.site_id, edit.id, "applying", snapshot=snap):
        return False
    _event(db, edit.client_id, edit.site_id, edit.id, "write", "sent", field=edit.field, post_id=edit.post_id)
    db.commit()
    return True


def _undo(db: Session, edit: SiteEdit, adapter, seen: PostState, written: PostState | None = None, state: str = "applying") -> None:
    """Сверка не сошлась: вернуть прежнее значение поля и проверить. Не вышло: unknown, решает человек.
    Прежнее значение пишется только если поле сейчас таково, каким сделали его мы: иначе его изменил кто-то еще
    (человек в админке WordPress, плагин), и чужое не затирается, решает человек (unknown, diverged). Наше значение,
    которое сайт сохранил с изменением (фильтр темы), узнается по ответу сайта на нашу запись: оно возвращается."""
    _step(db, edit, state, "verify", "error", reason="mismatch")
    if _is(seen, edit, "before"):  # поле уже прежнее: трогали лишнее, но не его
        return _finish(db, edit.id, state, "failed", "mismatch", "ok", "auto_rollback", rolled_back_at=now())
    if edit.field == TEXT:  # текст вернет только плагин, и он сверит его сам
        same = written is not None and seen.content_sha256 == written.content_sha256
    else:
        same = edit.link is None and written is not None and _same(getattr(seen, edit.field), getattr(written, edit.field))
    ours = same or _is(seen, edit, "after")
    if not ours:  # поле иное и не то, что сайт показал в ответе на нашу запись: его изменил кто-то еще
        return _finish(db, edit.id, state, "unknown", "diverged", "refused", "auto_rollback")
    _event(db, edit.client_id, edit.site_id, edit.id, "auto_rollback", "sent", field=edit.field)
    db.commit()
    try:
        _write(adapter, edit, seen, back=True)
    except EditError:
        pass  # исход проверит чтение ниже
    try:
        st = adapter.read_post(edit.post_id, deadline=adapter.deadline_in(CALL_DEADLINE))
    except EditError:
        return _finish(db, edit.id, state, "unknown", "rollback_unverified", "error", "auto_rollback")
    if _is(st, edit, "before"):
        return _finish(db, edit.id, state, "failed", "mismatch", "ok", "auto_rollback", rolled_back_at=now())
    _finish(db, edit.id, state, "unknown", "rollback_unverified", "error", "auto_rollback")


# ---------- откат и сверка ----------

def start_rollback(db: Session, *, client_id, site: Site | None, user_id, edit_id, editor, runner,
                   staff: bool = False, auto: bool = False) -> SiteEdit:
    """Откат одной кнопкой: вернуть прежнее значение. Владельцу разрешение на функцию не нужно (это возврат), сотруднику
    и page_improve (auto) нужно: без него они на сайт клиента не пишут. Доступ к сайту нужен всем."""
    return _start(db, client_id, site, user_id, edit_id, editor, runner, kind="rollback", staff=staff, auto=auto)


def start_check(db: Session, *, client_id, site: Site | None, user_id, edit_id, editor, runner,
                staff: bool = False, auto: bool = False) -> SiteEdit:
    """Сверка правки с неизвестным исходом: прочитать запись и решить, что произошло. Сотруднику нужно разрешение и здесь:
    без него к сайту ни одного запроса, сверить может владелец."""
    return _start(db, client_id, site, user_id, edit_id, editor, runner, kind="check", staff=staff, auto=auto)


def _start(db, client_id, site, user_id, edit_id, editor, runner, kind: str, staff: bool, auto: bool) -> SiteEdit:
    _require_wordpress(site)
    if not _job_slots.acquire(blocking=False):
        raise Refused("busy", 503, retry_after=30)
    try:
        _require_serving(db, client_id)
        _lock(db, client_id, site.id, user_id)
        _sweep(db, site.id)
        edit = _own_edit(db, client_id, site, edit_id, staff=staff)
        if staff and not old_allowed(db, site.id) or auto and not (edit.auto and _auto_on(db, site.id)):
            db.rollback()
            raise Refused("permission_off")
        want = "verified" if kind == "rollback" else "unknown"
        if edit.status != want:
            db.rollback()
            raise Refused("wrong_state")
        if _access_row(db, client_id, site) is None:
            db.rollback()
            raise Refused("no_access")
        if db.scalar(select(SiteEdit.id).where(SiteEdit.site_id == site.id, SiteEdit.status.in_(ACTIVE_STATES)).limit(1)):
            db.rollback()
            raise Refused("in_progress")
        if kind == "rollback":
            _rollback_limits(db, site.id, edit.id)
            edit.status, edit.phase = "rolling_back", "rollback"
        else:  # сверка идет в состоянии rolling_back без записи: чтобы одно действие на сайт за раз соблюдалось и здесь
            edit.status = "rolling_back"
        edit.error, edit.updated_at = None, now()
        _event(db, client_id, site.id, edit.id, kind + "_start", "ok", user_id=user_id, staff=staff)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            raise Refused("in_progress") from None
    except BaseException:
        _job_slots.release()
        raise
    number, phase = edit.id, edit.phase  # потоку только значения, как в approve
    fn = (lambda: run_rollback(number, editor, staff, auto)) if kind == "rollback" else (lambda: run_check(number, editor, phase))
    try:
        runner.submit(fn)
    except Exception:  # noqa: BLE001
        _job_slots.release()
        db.rollback()
        _set(db, client_id, site.id, edit.id, "rolling_back", status="verified" if kind == "rollback" else "unknown", error="not_started")
        db.commit()
    return edit


def _rollback_limits(db: Session, site_id, edit_id) -> None:
    """Записи отката тоже идут на сайт клиента: цикл «откат, проверка, откат» не обходит суточный предел."""
    base = select(func.count()).select_from(SiteEditEvent).where(SiteEditEvent.action == "rollback_write")
    if db.scalar(base.where(SiteEditEvent.edit_id == edit_id)) >= MAX_ROLLBACKS_PER_EDIT or db.scalar(
            base.where(SiteEditEvent.site_id == site_id, SiteEditEvent.at > now() - timedelta(hours=24))) >= MAX_ROLLBACKS_PER_DAY:
        db.rollback()
        raise Refused("rollback_limit", 429, retry_after=3600)


def run_rollback(edit_id, editor, staff: bool = False, auto: bool = False) -> None:
    """staff, auto: возвращает не владелец, поэтому разрешение нужно и перед самой записью."""
    try:
        with session_factory()() as db:
            # доступ сломался до возврата: на сайте по-прежнему наша правка, вернуть ее можно и потом
            _guard(db, edit_id, "rolling_back", lambda: _rollback(db, edit_id, editor, staff, auto), "verified")
    finally:
        _job_slots.release()


def _back(db: Session, edit_id, status: str, error: str, action: str) -> None:
    """Откат или сверка ничего не изменили: правка возвращается в прежнее состояние с кодом причины."""
    _finish(db, edit_id, "rolling_back", status, error, "refused", action)


def _rollback(db: Session, edit_id, editor, staff: bool, auto: bool) -> None:
    edit = db.get(SiteEdit, edit_id)
    if edit is None or edit.status != "rolling_back":
        return
    adapter = editor.open(db, edit.client_id)
    try:
        _step(db, edit, "rolling_back", "read_before", "sent", post_id=edit.post_id)
        if edit.field in RETIRE:
            from echo_api import site_retire

            return site_retire.rollback(db, edit, adapter, editor, lambda: _may_return(db, edit, staff, auto))
        code = _would_cut(edit, adapter)
        if code:
            return _back(db, edit_id, "verified", code, "rollback")
        try:
            st = adapter.read_post(edit.post_id, deadline=adapter.deadline_in(CALL_DEADLINE))
        except EditError as e:
            return _back(db, edit_id, "verified", "read_" + e.code, "rollback")
        code = _drift(db, edit, st)
        if code:
            return _back(db, edit_id, "verified", code, "rollback")
        if _is(st, edit, "before"):  # уже прежнее (клиент вернул сам)
            return _finish(db, edit_id, "rolling_back", "rolled_back", "already", "ok", "rollback", rolled_back_at=now())
        if not _is(st, edit, "after"):  # поле меняли после нас: чужое не затираем
            return _back(db, edit_id, "verified", "changed_since", "rollback")
        code = _may_return(db, edit, staff, auto)
        if code:
            return _back(db, edit_id, "verified", code, "rollback")
        _event(db, edit.client_id, edit.site_id, edit.id, "rollback_write", "sent", field=edit.field)
        db.commit()
        try:
            _write(adapter, edit, st, back=True)
        except EditError as e:
            if e.code == "conflict":
                return _back(db, edit_id, "verified", "changed_since", "rollback")
            if not e.sent:
                return _back(db, edit_id, "verified", "rollback_" + e.code, "rollback")
        try:
            after = adapter.read_post(edit.post_id, deadline=adapter.deadline_in(CALL_DEADLINE))
        except EditError as e:
            return _finish(db, edit_id, "rolling_back", "unknown", "verify_" + e.code, "error", "rollback")
        if _is(after, edit, "before"):
            return _finish(db, edit_id, "rolling_back", "rolled_back", None, "ok", "rollback", rolled_back_at=now())
        _finish(db, edit_id, "rolling_back", "unknown", "rollback_unverified", "error", "rollback")
    finally:
        adapter.close()


def _may_return(db: Session, edit: SiteEdit, staff: bool, auto: bool) -> str | None:
    """Последняя проверка перед записью возврата: код отказа или None. Замок сайта остается до фиксации."""
    _lock(db, edit.client_id, edit.site_id)
    if staff and not old_allowed(db, edit.site_id) or auto and not _auto_on(db, edit.site_id):  # выключили, пока возврат ждал очереди
        return "permission_off"
    return "restore_hold" if _restored(db) else None  # запрет включили, пока возврат ждал очереди


def run_check(edit_id, editor, phase) -> None:
    try:
        with session_factory()() as db:
            _guard(db, edit_id, "rolling_back", lambda: _check(db, edit_id, editor, phase), "unknown")
    finally:
        _job_slots.release()


def _check(db: Session, edit_id, editor, phase) -> None:
    """Состояние неизвестно: прочитать запись. Поле стало согласованным: правка действует. Прежнее: правка не применилась
    (или откат прошел). Иное: остается unknown, решает человек."""
    edit = db.get(SiteEdit, edit_id)
    if edit is None or edit.status != "rolling_back":
        return
    adapter = editor.open(db, edit.client_id)
    try:
        if edit.field in RETIRE:
            from echo_api import site_retire

            return site_retire.check(db, edit, adapter, editor, phase)
        try:
            st = adapter.read_post(edit.post_id, deadline=adapter.deadline_in(CALL_DEADLINE), text=edit.field in (LINK, TEXT))
        except EditError as e:
            return _finish(db, edit_id, "rolling_back", "unknown", "check_" + e.code, "error", "check")
        code = _drift(db, edit, st)
        if code:
            return _finish(db, edit_id, "rolling_back", "unknown", code, "refused", "check")
        if _is(st, edit, "after"):
            if _just_sent(db, edit_id, "rollback_write", "auto_rollback"):  # возврат еще может лечь на сайт
                return _finish(db, edit_id, "rolling_back", "unknown", "rollback_early", "ok", "check")
            if phase == "apply" and not _shown(st, edit):
                if _restored(db):  # запрет включили, пока сверка читала запись: убирать правку это уже запись на сайт
                    return _finish(db, edit_id, "rolling_back", "unknown", "restore_hold", "refused", "check")
                return _undo(db, edit, adapter, st, state="rolling_back")  # на странице правки не видно: убираем, как сразу после записи
            return _finish(db, edit_id, "rolling_back", "verified", None, "ok", "check", verified_at=now())
        if _is(st, edit, "before"):
            if phase == "rollback":
                return _finish(db, edit_id, "rolling_back", "rolled_back", None, "ok", "check", rolled_back_at=now())
            if _just_sent(db, edit_id, "write"):  # «не выполнено» закрыло бы и сверку, и возврат, а запись еще может лечь на сайт
                return _finish(db, edit_id, "rolling_back", "unknown", "too_early", "ok", "check")
            return _finish(db, edit_id, "rolling_back", "failed", "not_applied", "ok", "check")
        _finish(db, edit_id, "rolling_back", "unknown", "diverged", "refused", "check")
    finally:
        adapter.close()


def _just_sent(db: Session, edit_id, *actions) -> bool:
    return db.scalar(select(SiteEditEvent.id).where(SiteEditEvent.edit_id == edit_id, SiteEditEvent.action.in_(actions),
                                                    SiteEditEvent.outcome == "sent", SiteEditEvent.at > now() - SETTLE)
                     .limit(1)) is not None


# ---------- что видит кабинет ----------

STATUS_TEXT = {
    "proposed": "Ждет вашего согласия", "applying": "Записывается на сайт", "verified": "Выполнено и проверено на сайте",
    "failed": "Не выполнено, сайт в прежнем состоянии", "unknown": "Исход неизвестен: нужна проверка",
    "stale": "Запись на сайте изменилась, правка не применена", "rolling_back": "Идет откат или проверка",
    "rolled_back": "Откат выполнен", "rejected": "Отклонено", "expired": "Срок согласия вышел",
}


def _iso(value):
    if value is None:
        return None
    from datetime import UTC
    return (value if value.tzinfo else value.replace(tzinfo=UTC)).isoformat()


def edit_view(e: SiteEdit, permission: bool, staff: bool = False) -> dict:
    from echo_api import site_retire

    act = permission or not staff  # владелец возвращает и сверяет и без разрешения
    return {
        "id": str(e.id), "publication_id": str(e.publication_id) if e.publication_id else None,
        "old": e.publication_id is None, "auto": e.auto, "post_id": e.post_id, "post_url": e.post_url,
        "link": e.link and {"line": e.link["style"] != wp_links.WRAP,  # новый абзац «Читайте также» после before
                            **{k: e.link[k] for k in ("url", "title", "words", "before", "after")}},
        "retire": site_retire.view(e, staff),
        "field": e.field, "before": e.before_value, "after": e.after_value, "basis": e.basis, "status": e.status,
        "status_text": STATUS_TEXT.get(e.status, e.status), "error": e.error, "before_sha": e.before_sha,
        "created_at": _iso(e.created_at), "expires_at": _iso(e.expires_at), "approved_at": _iso(e.approved_at),
        "verified_at": _iso(e.verified_at), "rolled_back_at": _iso(e.rolled_back_at),
        "can_approve": e.status == "proposed" and permission and not e.auto,
        "can_reject": e.status == "proposed" and not e.auto,
        "can_rollback": e.status == "verified" and act, "can_check": e.status == "unknown" and act,
    }


# по этим строкам видно, кто начал правку и было ли у владельца разрешение на обычные
_HINTS = ("permission_on", "permission_off", "proposed", "approved", "rejected", "limit", "rollback_start", "check_start")


def event_view(ev: SiteEditEvent) -> dict:
    return {"at": _iso(ev.at), "edit_id": str(ev.edit_id) if ev.edit_id else None, "actor": ev.actor_role,
            "action": ev.action, "outcome": ev.outcome, "detail": ev.detail or {}}


def hide_auto(out: dict) -> dict:
    """Ответ view для поддержки. Правка без согласия значит, что запись слабая по числам Google, а их поддержка не видит
    (решение 110). Об этом говорят и строки журнала _HINTS, поэтому для поддержки их нет ни у одной правки."""
    return {**out, "edits": [{**e, "auto": False} for e in out["edits"]],
            "journal": [ev for ev in out["journal"] if ev["action"] not in _HINTS]}


def view(db: Session, client_id, site: Site | None, *, staff: bool = False) -> dict:
    """Ответ GET /api/site/edit. Сайт не вызывается. old: разрешение на старые записи (Issue #1590): open (доступ сайта их
    открывает, по последней проверке), enabled (владелец разрешил), allowed (сотрудник может править), auto (заголовки
    слабых записей меняем сами: принят нынешний текст).
    retire: почему объединять и убирать старые статьи нельзя (null: можно), current: принят нынешний текст разрешения.
    staff: экран сотрудника в карточке клиента, только правки старых записей. Клиент видит из них лишь дошедшие до сайта:
    предложения старых записей согласует не он."""
    out: dict = {"available": False, "reason": None, "enabled": False, "note": NOTE,
           "site_url": None if site is None else site.url, "limits": {
        "per_day": MAX_PER_DAY, "used_today": 0, "proposals_per_hour": MAX_PROPOSALS_PER_HOUR, "open": MAX_OPEN,
        "title_max": LIMITS["title"], "excerpt_max": LIMITS["excerpt"]}, "posts": [], "edits": [], "journal": [],
        "old": {"open": False, "enabled": False, "allowed": False, "auto": False, "text": False, "retire": "no_access", "current": False,
                "version": OLD_VERSION}}
    if site is None:
        out["reason"] = "no_site"
        return out
    if site.engine != "wordpress":
        out["reason"] = "not_wordpress"
        return out
    from echo_api import site_retire

    row = _access_row(db, client_id, site)
    out["available"] = row is not None
    if not out["available"]:
        out["reason"] = "no_access"
    _lock(db, client_id, site.id)
    _sweep(db, site.id)
    db.commit()
    out["enabled"] = enabled(db, site.id)
    out["old"].update(open=row is not None and row.can_reconcile, enabled=old_enabled(db, site.id),
                      allowed=old_allowed(db, site.id), auto=auto_allowed(db, site.id),
                      text=text_allowed(db, site.id), retire=site_retire.off_code(db, client_id, site),
                      current=old_allowed(db, site.id) and accepted_text(db, site.id, (OLD_VERSION,)))
    out["limits"]["used_today"] = db.scalar(select(func.count()).select_from(SiteEdit).where(
        SiteEdit.site_id == site.id, SiteEdit.applying_at > func.now() - text("interval '24 hours'")))
    old = SiteEdit.publication_id.is_(None)
    wrote = SiteEdit.snapshot.is_not(None)  # прежнее состояние сохраняется прямо перед записью на сайт
    shown = and_(old, or_(~SiteEdit.auto, wrote)) if staff else or_(_BY_OWNER, wrote)
    edits = db.scalars(select(SiteEdit).where(SiteEdit.site_id == site.id, shown).order_by(SiteEdit.created_at.desc())
                       .limit(LIST_LIMIT)).all()
    out["edits"] = [edit_view(e, out["old"]["allowed"] if staff else out["enabled"], staff) for e in edits]
    if staff:
        return out
    if out["available"]:
        out["posts"] = eligible(db, client_id, site)
    events = db.scalars(select(SiteEditEvent).where(
        SiteEditEvent.site_id == site.id, SiteEditEvent.action != "proposal_read", SiteEditEvent.actor_role != "admin",
        or_(SiteEditEvent.edit_id.is_(None), SiteEditEvent.edit_id.not_in(
            select(SiteEdit.id).where(SiteEdit.site_id == site.id, ~_BY_OWNER, ~wrote))))
        .order_by(SiteEditEvent.id.desc()).limit(EVENT_LIMIT)).all()
    out["journal"] = [event_view(ev) for ev in events]
    return out


def text_view(db: Session, client_id, site: Site | None, edit_id, *, staff: bool = False) -> dict:
    """Прежний и новый текст рядом. Сайт не вызывается. Владелец видит только то, что шло на сайт, как и в списке."""
    try:
        eid = uuid.UUID(str(edit_id))
    except ValueError:
        raise Refused("not_found", 404) from None
    body = db.scalar(select(SiteEdit.body).where(
        SiteEdit.id == eid, SiteEdit.client_id == client_id, SiteEdit.site_id == _require_wordpress(site).id,
        *(() if staff else (SiteEdit.snapshot.is_not(None),))))
    if body is None:
        raise Refused("not_found", 404)
    return {"before": wp_text.outline(body["before"]), "after": wp_text.outline(body["after"]),
            "dropped": body["dropped"], "moved": body["moved"]}


def overlay_plan(db: Session, client_id, site: Site | None, plan):
    """Для плана оптимизации (#364): пункты, которые закрывает безопасная правка, получают adapter.available = true, когда
    функция включена и доступ к сайту действует. Сохраненный в базе план не меняется (копия)."""
    if not isinstance(plan, dict) or site is None or site.engine != "wordpress":
        return plan
    if not enabled(db, site.id) or _access_row(db, client_id, site) is None:
        return plan
    import copy

    out = copy.deepcopy(plan)
    for item in out.get("items") or []:
        ad = item.get("adapter") if isinstance(item, dict) else None
        if isinstance(ad, dict) and item.get("id") in EDIT_ITEMS and ad.get("fits"):
            ad["available"] = True
            ad["note"] = NOTE
    return out
