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
from datetime import timedelta
from urllib.parse import urlsplit

from sqlalchemy import func, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from echo_api import crypto, service_hold, work_access, wp_credentials
from echo_api.database import session_factory
from echo_api.models import AppUser, Article, Client, Publication, Site, SiteEdit, SiteEditEvent, SiteEditSetting, now
from echo_api.publishing.base import fit_target
from echo_api.publishing.channels import wordpress_target
from echo_api.publishing.wordpress import EDIT_FIELDS, EditError, PostState, WordPressAdapter

log = logging.getLogger("echo_api.site_edit")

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
MAX_READERS = 4            # одновременных чтений сайта запросами кабинета (предложения), дальше 503 busy
LIST_LIMIT = 30
EVENT_LIMIT = 50
ELIGIBLE_LIMIT = 200
# пункты плана оптимизации, которые закрывает правка заголовка или краткого описания записи
EDIT_ITEMS = frozenset(("title_missing", "title_length", "title_duplicate", "description_missing", "description_length"))
BASIS_RE = re.compile(r"^[a-z][a-z0-9_]{0,38}$")
OPEN_STATES = ("proposed",)
ACTIVE_STATES = ("applying", "rolling_back")
_BAD_CHARS = frozenset({"Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp"})
_POST_ID_RE = r"^[0-9]{1,12}$"

NOTE = ("Безопасная правка меняет только заголовок и краткое описание записей, опубликованных Echo AI, и только после вашего "
        "согласия на каждую правку. Что станет описанием страницы для поиска, зависит от темы и плагинов сайта: мы меняем "
        "поле записи и проверяем его на сайте, а не обещаем вид сниппета и позиции.")


class Refused(Exception):
    """Правка отклонена до обращения к сайту (или обращение не удалось). code для кабинета, status HTTP, extra в тело."""

    def __init__(self, code: str, status: int = 409, **extra):
        super().__init__(code)
        self.code, self.status, self.extra = code, status, extra


def _require_serving(db: Session, client_id) -> None:
    """Правки сайта стоят при остановке по заявке на удаление и статусу клиента (service_hold, #627, ступень «легкая»):
    до обращения к сайту клиента. Не пауза публикаций: ее снимает кнопка админа, остановку нет."""
    if service_hold.service_hold(db, client_id) is not None:
        db.rollback()
        raise Refused("service_hold")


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
_inflight: dict = {}  # site_id -> чтений предложений в работе (в этом процессе)
_inflight_lock = threading.Lock()


def get_runner():
    return _runner


def release_job() -> None:
    _job_slots.release()


class Editor:
    """Адаптер WordPress клиента для правки. Тесты подменяют adapter_factory (поддельный сайт, настоящих запросов нет)."""

    def __init__(self, adapter_factory=None):
        self._factory = adapter_factory or self._real

    @staticmethod
    def _real(creds):
        # секрет метки здесь не нужен (адаптер только читает и правит записи), а процесс API его не знает (решение 74)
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


def preview_sha(post_id: int, field: str, before: str, after: str, modified: str) -> str:
    """Что именно видел клиент: запись, поле, прежнее и новое значение и метка изменения записи на сайте."""
    return hashlib.sha256(json.dumps([post_id, field, before, after, modified], ensure_ascii=False).encode()).hexdigest()


def _snapshot(st: PostState) -> dict:
    return {"status": st.status, "slug": st.slug, "link": st.link, "title": st.title, "excerpt": st.excerpt,
            "content_sha256": st.content_sha256, "categories": list(st.categories), "modified": st.modified,
            "extra": dict(st.extra)}


# ---------- журнал, блокировки, служебное ----------

def _event(db: Session, client_id, site_id, edit_id, action: str, outcome: str, *, user_id=None, **detail) -> None:
    _rows(db, client_id, site_id, user_id)
    db.add(SiteEditEvent(client_id=client_id, site_id=site_id, edit_id=edit_id, actor_role="client" if user_id else "system",
                         actor_user_id=user_id, action=action, outcome=outcome, detail=detail))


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
    return bool(db.scalar(select(SiteEditSetting.enabled).where(SiteEditSetting.site_id == site_id)))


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

def set_permission(db: Session, *, client_id, site: Site | None, user_id, on: bool, seen: str | None = None) -> None:
    """Включить или выключить функцию. Включить можно только для сайта на WordPress с действующим доступом.
    seen: адрес сайта, который человек видел, когда разрешал; без него или с другим не включаем (Issue #1495).
    Выключение снимает открытые предложения: согласие на них клиент давать больше не может."""
    site = _require_wordpress(site)
    if on and not wp_credentials.same_site(seen, site.url):
        raise Refused("site_changed")
    if on and _access_row(db, client_id, site) is None:
        raise Refused("no_access")
    _lock(db, client_id, site.id, user_id)
    if on:  # пока ждали, сохранили другой сайт или отключили доступ: согласие давали не на это
        db.expire_all()
        site = _require_wordpress(site_of(db, client_id))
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
        _reject_open(db, client_id, site.id, user_id, "permission_off")
    db.commit()


def _reject_open(db: Session, client_id, site_id, user_id, reason: str) -> None:
    for edit_id in db.scalars(update(SiteEdit).where(SiteEdit.site_id == site_id, SiteEdit.status == "proposed")
                              .values(status="rejected", error=reason, updated_at=func.now())
                              .returning(SiteEdit.id)).all():
        _event(db, client_id, site_id, edit_id, "rejected", "ok", user_id=user_id, reason=reason)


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
    _reject_open(db, client_id, site.id, user_id, "site_changed")
    return was_on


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


def _site_error(e: EditError) -> Refused:
    return Refused("site_error", 502, reason=e.code)


# ---------- предложение (предпросмотр) ----------

def propose(db: Session, *, client_id, site: Site | None, user_id, publication_id, field: str, value, basis: str, editor) -> SiteEdit:
    """Прочитать запись и сохранить предложение «было / станет». На сайт идет один GET. Ничего не меняется."""
    _require_wordpress(site)
    _require_paid_edit(db, client_id)
    if field not in EDIT_FIELDS:
        raise Refused("bad_value", 422)
    new = normalize_value(field, value)
    basis = basis if isinstance(basis, str) and BASIS_RE.match(basis) and (basis == "manual" or basis in EDIT_ITEMS) else "manual"
    if not enabled(db, site.id):
        raise Refused("permission_off")
    pub = _eligible_pub(db, client_id, site, publication_id)
    _lock(db, client_id, site.id)
    _sweep(db, site.id)
    db.commit()
    _proposal_limits(db, site.id, _inflight.get(site.id, 0))
    if not _read_slots.acquire(blocking=False):
        raise Refused("busy", 503, retry_after=30)
    with _inflight_lock:  # чтения этого сайта, начатые, но еще не записанные: считаются в часовом пределе
        _inflight[site.id] = _inflight.get(site.id, 0) + 1
    read_id = None
    try:
        try:
            st = _read(db, client_id, editor, int(pub.external_id))
        finally:
            read_id = _note_read(db, client_id, site.id)  # каждое чтение сайта идет в часовой предел, даже без предложения
    finally:
        _read_slots.release()
        with _inflight_lock:
            _inflight[site.id] = _inflight.get(site.id, 1) - 1
            if _inflight[site.id] <= 0:
                _inflight.pop(site.id, None)
    code = _ownership(pub, st)
    if code:
        raise Refused(code)
    before = st.title if field == "title" else st.excerpt
    if _same(before, new):
        raise Refused("no_change")
    _lock(db, client_id, site.id, user_id)
    if not enabled(db, site.id):  # выключили, пока читали сайт
        db.rollback()
        raise Refused("permission_off")
    try:
        _proposal_limits(db, site.id, 0, read_id)  # пределы еще раз под блокировкой: параллельные предложения не проходят сверх них
    except Refused:
        db.rollback()
        raise
    edit = SiteEdit(client_id=client_id, site_id=site.id, publication_id=pub.id, post_id=st.post_id, post_url=pub.url[:1000],
                    field=field, before_value=before, after_value=new, before_modified=st.modified,
                    before_sha=preview_sha(st.post_id, field, before, new, st.modified), basis=basis, status="proposed",
                    proposed_by=user_id, expires_at=now() + PROPOSAL_TTL)
    db.add(edit)
    try:
        db.flush()
    except IntegrityError:  # уже есть открытое предложение на эту запись и поле
        db.rollback()
        raise Refused("already_proposed") from None
    _event(db, client_id, site.id, edit.id, "proposed", "ok", user_id=user_id, field=field, post_id=st.post_id, basis=basis)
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


def _proposal_limits(db: Session, site_id, inflight: int, before_id: int | None = None) -> None:
    """Предел чтений сайта предложениями в час (читает каждое предложение, в том числе без итога) и открытых предложений.
    inflight: чтения этого процесса, еще не записанные; before_id: считать только чтения раньше этого (перепроверка
    под блокировкой: k-е чтение за час проходит, если k не больше предела)."""
    q = select(func.count()).select_from(SiteEditEvent).where(
        SiteEditEvent.site_id == site_id, SiteEditEvent.action == "proposal_read", SiteEditEvent.at > now() - timedelta(hours=1))
    if before_id is not None:
        q = q.where(SiteEditEvent.id < before_id)
    hour = db.scalar(q)
    if hour + inflight >= MAX_PROPOSALS_PER_HOUR:
        raise Refused("rate_limited", 429, retry_after=600)
    if db.scalar(select(func.count()).select_from(SiteEdit).where(SiteEdit.site_id == site_id,
                                                                  SiteEdit.status == "proposed")) >= MAX_OPEN:
        raise Refused("too_many_open")


def _read(db: Session, client_id, editor, post_id: int) -> PostState:
    adapter = editor.open(db, client_id)
    try:
        return adapter.read_post(post_id, deadline=adapter.deadline_in(CALL_DEADLINE))
    except EditError as e:
        raise _site_error(e) from None
    finally:
        adapter.close()


def _own_edit(db: Session, client_id, site: Site | None, edit_id, lock: bool = False) -> SiteEdit:
    site = _require_wordpress(site)
    try:
        eid = uuid.UUID(str(edit_id))
    except ValueError:
        raise Refused("not_found", 404) from None
    q = select(SiteEdit).where(SiteEdit.id == eid, SiteEdit.client_id == client_id, SiteEdit.site_id == site.id)
    edit = db.scalar(q.with_for_update().execution_options(populate_existing=True) if lock else q)
    if edit is None:
        raise Refused("not_found", 404)
    return edit


def reject(db: Session, *, client_id, site: Site | None, user_id, edit_id) -> SiteEdit:
    _lock(db, client_id, _require_wordpress(site).id, user_id)
    edit = _own_edit(db, client_id, site, edit_id, lock=True)
    if edit.status != "proposed":
        raise Refused("not_proposed")
    edit.status, edit.error, edit.updated_at = "rejected", "client", now()
    _event(db, client_id, site.id, edit.id, "rejected", "ok", user_id=user_id, reason="client")
    db.commit()
    return edit


# ---------- согласие и запись ----------

def approve(db: Session, *, client_id, site: Site | None, user_id, edit_id, sha, editor, runner) -> SiteEdit:
    """Согласие владельца: занять действие (все проверки под блокировкой сайта) и отдать запись потоку."""
    _require_wordpress(site)
    if not _job_slots.acquire(blocking=False):
        raise Refused("busy", 503, retry_after=30)
    try:
        edit = _claim_apply(db, client_id, site, user_id, edit_id, sha)
    except BaseException:
        _job_slots.release()
        raise
    try:
        runner.submit(lambda: run_apply(edit.id, editor))
    except Exception:  # noqa: BLE001 - пул не принял работу: слот освобождается, запись на сайт не начиналась
        _job_slots.release()
        db.rollback()
        _set(db, client_id, site.id, edit.id, "applying", status="failed", error="not_started")
        _event(db, client_id, site.id, edit.id, "approved", "error", reason="not_started")
        db.commit()
    return edit


def _claim_apply(db: Session, client_id, site: Site, user_id, edit_id, sha) -> SiteEdit:
    _require_paid_edit(db, client_id)
    _lock(db, client_id, site.id, user_id)
    _sweep(db, site.id)
    edit = _own_edit(db, client_id, site, edit_id, lock=True)
    if edit.status == "expired":
        db.commit()  # метка устаревшего предложения сохраняется
        raise Refused("expired")
    if edit.status != "proposed":
        db.rollback()
        raise Refused("not_proposed")
    if not isinstance(sha, str) or sha != edit.before_sha:
        db.rollback()
        raise Refused("preview_changed")
    if not enabled(db, site.id):
        db.rollback()
        raise Refused("permission_off")
    if _access_row(db, client_id, site) is None:
        db.rollback()
        raise Refused("no_access")
    if db.scalar(select(SiteEdit.id).where(SiteEdit.site_id == site.id, SiteEdit.status.in_(ACTIVE_STATES)).limit(1)):
        db.rollback()
        raise Refused("in_progress")
    used = db.scalar(select(func.count()).select_from(SiteEdit).where(
        SiteEdit.site_id == site.id, SiteEdit.applying_at > func.now() - text("interval '24 hours'")))
    if used >= MAX_PER_DAY:
        _event(db, client_id, site.id, edit.id, "limit", "refused", user_id=user_id, limit=MAX_PER_DAY)
        db.commit()
        raise Refused("daily_limit", 429, retry_after=3600)
    edit.status, edit.phase, edit.error = "applying", "apply", None
    edit.approved_by, edit.approved_at, edit.applying_at, edit.updated_at = user_id, now(), now(), now()
    _event(db, client_id, site.id, edit.id, "approved", "ok", user_id=user_id, field=edit.field, post_id=edit.post_id)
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


def _guard(db: Session, edit_id, expect: str, fn) -> None:
    try:
        fn()
    except Refused as e:
        db.rollback()
        _finish(db, edit_id, expect, "failed", e.code, "refused")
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
    other = "excerpt" if edit.field == "title" else "title"
    rest_same = (st.has_marker and st.status == snap["status"] and st.slug == snap["slug"] and st.link == snap["link"]
                 and st.content_sha256 == snap["content_sha256"] and list(st.categories) == snap["categories"]
                 and dict(st.extra) == snap.get("extra", dict(st.extra)) and _same(getattr(st, other), snap[other]))
    now_value = getattr(st, edit.field)
    if rest_same and _same(now_value, edit.after_value):
        return "ok"
    if rest_same and _same(now_value, edit.before_value):
        return "unchanged"
    return "mismatch"


def _apply(db: Session, edit_id, editor) -> None:
    edit = db.get(SiteEdit, edit_id)
    if edit is None or edit.status != "applying":
        return
    _require_paid_edit(db, edit.client_id)
    pub = db.get(Publication, edit.publication_id)
    adapter = editor.open(db, edit.client_id)  # Refused: no_access, reconnect_needed
    try:
        _step(db, edit, "applying", "read_before", "sent", post_id=edit.post_id)
        try:
            st = adapter.read_post(edit.post_id, deadline=adapter.deadline_in(CALL_DEADLINE))
        except EditError as e:
            return _finish(db, edit_id, "applying", "failed", "read_" + e.code, "error", "read_before")
        code = _ownership(pub, st)
        if code:
            return _finish(db, edit_id, "applying", "failed", code, "refused", "read_before")
        if not _same(st.title if edit.field == "title" else st.excerpt, edit.before_value) or st.modified != edit.before_modified:
            return _finish(db, edit_id, "applying", "stale", "changed_on_site", "refused", "read_before")
        if not enabled(db, edit.site_id):  # разрешение сняли после согласия
            return _finish(db, edit_id, "applying", "failed", "permission_off", "refused", "read_before")
        # Повтор после чтения: оплата могла измениться между согласованием и внешней записью.
        _require_paid_edit(db, edit.client_id)
        snap = _snapshot(st)
        if not _set(db, edit.client_id, edit.site_id, edit_id, "applying", snapshot=snap):
            return db.rollback()
        _event(db, edit.client_id, edit.site_id, edit.id, "write", "sent", field=edit.field, post_id=edit.post_id)
        db.commit()  # прежнее состояние сохранено до записи: оборвавшееся действие можно сверить и откатить
        write_error, written = None, None
        try:
            written = adapter.update_post(edit.post_id, edit.field, edit.after_value,
                                          deadline=adapter.deadline_in(CALL_DEADLINE))
        except EditError as e:
            if not e.sent:  # запрос не принят: сайт не менялся
                return _finish(db, edit_id, "applying", "failed", "write_" + e.code, "error", "write")
            write_error = e.code
        try:
            after = adapter.read_post(edit.post_id, deadline=adapter.deadline_in(CALL_DEADLINE))
        except EditError as e:
            return _finish(db, edit_id, "applying", "unknown", "verify_" + e.code, "error", "verify")
        verdict = _verdict(snap, after, edit)
        if verdict == "ok":
            return _finish(db, edit_id, "applying", "verified", write_error and "reply_lost", "ok", "verify",
                           verified_at=now())
        if verdict == "unchanged":
            if write_error is not None:
                # ответ на запись потерян: запрос мог дойти и лечь на сайт позже проверочного чтения, «не вышло» не утверждаем
                return _finish(db, edit_id, "applying", "unknown", "reply_unconfirmed", "error", "verify")
            if written is not None and _same(getattr(written, edit.field), edit.after_value):
                # сайт в ответе на запись показал новое значение, а чтение отдало прежнее (кеш): исход неясен, не «не вышло»
                return _finish(db, edit_id, "applying", "unknown", "read_stale", "error", "verify")
            return _finish(db, edit_id, "applying", "failed", "not_applied", "error", "verify")
        _undo(db, edit, adapter, snap, after, written)
    finally:
        adapter.close()


def _undo(db: Session, edit: SiteEdit, adapter, snap: dict, seen: PostState, written: PostState | None = None) -> None:
    """Сверка не сошлась: вернуть прежнее значение поля и проверить. Не вышло: unknown, решает человек.
    Прежнее значение пишется только если поле сейчас таково, каким сделали его мы: иначе его изменил кто-то еще
    (человек в админке WordPress, плагин), и чужое не затирается, решает человек (unknown, diverged). Наше значение,
    которое сайт сохранил с изменением (фильтр темы), узнается по ответу сайта на нашу запись: оно возвращается."""
    _step(db, edit, "applying", "verify", "error", reason="mismatch")
    now_value = getattr(seen, edit.field)
    if _same(now_value, edit.before_value):  # поле уже прежнее: трогали лишнее, но не его
        return _finish(db, edit.id, "applying", "failed", "mismatch", "ok", "auto_rollback", rolled_back_at=now())
    ours = _same(now_value, edit.after_value) or (written is not None and _same(now_value, getattr(written, edit.field)))
    if not ours:  # поле иное и не то, что сайт показал в ответе на нашу запись: его изменил кто-то еще
        return _finish(db, edit.id, "applying", "unknown", "diverged", "refused", "auto_rollback")
    _event(db, edit.client_id, edit.site_id, edit.id, "auto_rollback", "sent", field=edit.field)
    db.commit()
    try:
        adapter.update_post(edit.post_id, edit.field, edit.before_value, deadline=adapter.deadline_in(CALL_DEADLINE))
    except EditError:
        pass  # исход проверит чтение ниже
    try:
        st = adapter.read_post(edit.post_id, deadline=adapter.deadline_in(CALL_DEADLINE))
    except EditError:
        return _finish(db, edit.id, "applying", "unknown", "rollback_unverified", "error", "auto_rollback")
    if _same(getattr(st, edit.field), edit.before_value):
        return _finish(db, edit.id, "applying", "failed", "mismatch", "ok", "auto_rollback", rolled_back_at=now())
    _finish(db, edit.id, "applying", "unknown", "rollback_unverified", "error", "auto_rollback")


# ---------- откат и сверка ----------

def start_rollback(db: Session, *, client_id, site: Site | None, user_id, edit_id, editor, runner) -> SiteEdit:
    """Откат одной кнопкой: вернуть прежнее значение. Разрешение на функцию не нужно (это возврат), доступ к сайту нужен."""
    return _start(db, client_id, site, user_id, edit_id, editor, runner, kind="rollback")


def start_check(db: Session, *, client_id, site: Site | None, user_id, edit_id, editor, runner) -> SiteEdit:
    """Сверка правки с неизвестным исходом: прочитать запись и решить, что произошло."""
    return _start(db, client_id, site, user_id, edit_id, editor, runner, kind="check")


def _start(db, client_id, site, user_id, edit_id, editor, runner, kind: str) -> SiteEdit:
    _require_wordpress(site)
    if not _job_slots.acquire(blocking=False):
        raise Refused("busy", 503, retry_after=30)
    try:
        _require_serving(db, client_id)
        _lock(db, client_id, site.id, user_id)
        _sweep(db, site.id)
        edit = _own_edit(db, client_id, site, edit_id, lock=True)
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
        _event(db, client_id, site.id, edit.id, kind + "_start", "ok", user_id=user_id)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            raise Refused("in_progress") from None
    except BaseException:
        _job_slots.release()
        raise
    fn = (lambda: run_rollback(edit.id, editor)) if kind == "rollback" else (lambda: run_check(edit.id, editor, edit.phase))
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


def run_rollback(edit_id, editor) -> None:
    try:
        with session_factory()() as db:
            _guard(db, edit_id, "rolling_back", lambda: _rollback(db, edit_id, editor))
    finally:
        _job_slots.release()


def _back(db: Session, edit_id, status: str, error: str, action: str) -> None:
    """Откат или сверка ничего не изменили: правка возвращается в прежнее состояние с кодом причины."""
    _finish(db, edit_id, "rolling_back", status, error, "refused", action)


def _rollback(db: Session, edit_id, editor) -> None:
    edit = db.get(SiteEdit, edit_id)
    if edit is None or edit.status != "rolling_back":
        return
    pub = db.get(Publication, edit.publication_id)
    adapter = editor.open(db, edit.client_id)
    try:
        _step(db, edit, "rolling_back", "read_before", "sent", post_id=edit.post_id)
        try:
            st = adapter.read_post(edit.post_id, deadline=adapter.deadline_in(CALL_DEADLINE))
        except EditError as e:
            return _back(db, edit_id, "verified", "read_" + e.code, "rollback")
        code = _ownership(pub, st)
        if code:
            return _back(db, edit_id, "verified", code, "rollback")
        now_value = getattr(st, edit.field)
        if _same(now_value, edit.before_value):  # уже прежнее (клиент вернул сам)
            return _finish(db, edit_id, "rolling_back", "rolled_back", "already", "ok", "rollback", rolled_back_at=now())
        if not _same(now_value, edit.after_value):  # поле меняли после нас: чужое не затираем
            return _back(db, edit_id, "verified", "changed_since", "rollback")
        _event(db, edit.client_id, edit.site_id, edit.id, "rollback_write", "sent", field=edit.field)
        db.commit()
        try:
            adapter.update_post(edit.post_id, edit.field, edit.before_value, deadline=adapter.deadline_in(CALL_DEADLINE))
        except EditError as e:
            if not e.sent:
                return _back(db, edit_id, "verified", "rollback_" + e.code, "rollback")
        try:
            after = adapter.read_post(edit.post_id, deadline=adapter.deadline_in(CALL_DEADLINE))
        except EditError as e:
            return _finish(db, edit_id, "rolling_back", "unknown", "verify_" + e.code, "error", "rollback")
        if _same(getattr(after, edit.field), edit.before_value):
            return _finish(db, edit_id, "rolling_back", "rolled_back", None, "ok", "rollback", rolled_back_at=now())
        _finish(db, edit_id, "rolling_back", "unknown", "rollback_unverified", "error", "rollback")
    finally:
        adapter.close()


def run_check(edit_id, editor, phase) -> None:
    try:
        with session_factory()() as db:
            _guard(db, edit_id, "rolling_back", lambda: _check(db, edit_id, editor, phase))
    finally:
        _job_slots.release()


def _check(db: Session, edit_id, editor, phase) -> None:
    """Состояние неизвестно: прочитать запись. Поле стало согласованным: правка действует. Прежнее: правка не применилась
    (или откат прошел). Иное: остается unknown, решает человек."""
    edit = db.get(SiteEdit, edit_id)
    if edit is None or edit.status != "rolling_back":
        return
    pub = db.get(Publication, edit.publication_id)
    adapter = editor.open(db, edit.client_id)
    try:
        try:
            st = adapter.read_post(edit.post_id, deadline=adapter.deadline_in(CALL_DEADLINE))
        except EditError as e:
            return _finish(db, edit_id, "rolling_back", "unknown", "check_" + e.code, "error", "check")
        code = _ownership(pub, st)
        if code:
            return _finish(db, edit_id, "rolling_back", "unknown", code, "refused", "check")
        value = getattr(st, edit.field)
        if _same(value, edit.after_value):
            return _finish(db, edit_id, "rolling_back", "verified", None, "ok", "check", verified_at=now())
        if _same(value, edit.before_value):
            if phase == "rollback":
                return _finish(db, edit_id, "rolling_back", "rolled_back", None, "ok", "check", rolled_back_at=now())
            return _finish(db, edit_id, "rolling_back", "failed", "not_applied", "ok", "check")
        _finish(db, edit_id, "rolling_back", "unknown", "diverged", "refused", "check")
    finally:
        adapter.close()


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


def edit_view(e: SiteEdit, permission: bool) -> dict:
    return {
        "id": str(e.id), "publication_id": str(e.publication_id), "post_id": e.post_id, "post_url": e.post_url,
        "field": e.field, "before": e.before_value, "after": e.after_value, "basis": e.basis, "status": e.status,
        "status_text": STATUS_TEXT.get(e.status, e.status), "error": e.error, "before_sha": e.before_sha,
        "created_at": _iso(e.created_at), "expires_at": _iso(e.expires_at), "approved_at": _iso(e.approved_at),
        "verified_at": _iso(e.verified_at), "rolled_back_at": _iso(e.rolled_back_at),
        "can_approve": e.status == "proposed" and permission, "can_reject": e.status == "proposed",
        "can_rollback": e.status == "verified", "can_check": e.status == "unknown",
    }


def event_view(ev: SiteEditEvent) -> dict:
    return {"at": _iso(ev.at), "edit_id": str(ev.edit_id) if ev.edit_id else None, "actor": ev.actor_role,
            "action": ev.action, "outcome": ev.outcome, "detail": ev.detail or {}}


def view(db: Session, client_id, site: Site | None) -> dict:
    """Ответ GET /api/site/edit. Сайт не вызывается."""
    out = {"available": False, "reason": None, "enabled": False, "note": NOTE,
           "site_url": None if site is None else site.url, "limits": {
        "per_day": MAX_PER_DAY, "used_today": 0, "proposals_per_hour": MAX_PROPOSALS_PER_HOUR, "open": MAX_OPEN,
        "title_max": LIMITS["title"], "excerpt_max": LIMITS["excerpt"]}, "posts": [], "edits": [], "journal": []}
    if site is None:
        out["reason"] = "no_site"
        return out
    if site.engine != "wordpress":
        out["reason"] = "not_wordpress"
        return out
    out["available"] = _access_row(db, client_id, site) is not None
    if not out["available"]:
        out["reason"] = "no_access"
    _lock(db, client_id, site.id)
    _sweep(db, site.id)
    db.commit()
    out["enabled"] = enabled(db, site.id)
    out["limits"]["used_today"] = db.scalar(select(func.count()).select_from(SiteEdit).where(
        SiteEdit.site_id == site.id, SiteEdit.applying_at > func.now() - text("interval '24 hours'")))
    if out["available"]:
        out["posts"] = eligible(db, client_id, site)
    edits = db.scalars(select(SiteEdit).where(SiteEdit.site_id == site.id).order_by(SiteEdit.created_at.desc())
                       .limit(LIST_LIMIT)).all()
    out["edits"] = [edit_view(e, out["enabled"]) for e in edits]
    events = db.scalars(select(SiteEditEvent).where(SiteEditEvent.site_id == site.id, SiteEditEvent.action != "proposal_read").order_by(SiteEditEvent.id.desc())
                        .limit(EVENT_LIMIT)).all()
    out["journal"] = [event_view(ev) for ev in events]
    return out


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
