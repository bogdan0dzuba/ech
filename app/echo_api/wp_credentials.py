"""Доступ к сайту клиента на WordPress: логин и пароль приложения (решение 76, Issue #108).

Правила:
- Принимается только пароль приложения WordPress: 24 буквы и цифры (WordPress выдает его группами по 4 через пробел).
  Иное значение (основной пароль) отклоняется до любого запроса и никуда не отправляется. Если WordPress умеет
  (5.7+), он сам подтверждает, что вход идет паролем приложения; ответ «это не пароль приложения» отклоняет доступ.
- Права минимальные: нужна публикация записей (роль «Автор»); права администратора (настройки, плагины,
  пользователи, темы) и unfiltered_html («Редактор» обычного WordPress) отклоняются. Автоматическую сверку после
  сбоя связи (can_reconcile) дает право edit_others_posts без unfiltered_html, без него спорные случаи решает человек.
- Сохраняется только проверенный доступ: проверка на сайте прошла, иначе в базе ничего не меняется.
- Пароль шифруется ключом TOKEN_ENC_KEY (crypto.py), в AAD клиент, адрес сайта и логин: шифртекст не читается
  в чужой строке, а подмена адреса в базе не отправит пароль на другой сайт (расшифровка не пройдет).
- Пароль уходит только на сохраненный адрес; смена адреса сайта в кабинете стирает доступ (reason site_changed).
- Отключение стирает пароль, логин и адрес у нас, затем пытается удалить пароль приложения на сайте.
- Обращения к сайту клиента не чаще раза в CHECK_INTERVAL секунд на клиента (счетчик в базе).
- Пароль не попадает в журналы, ответы API, журнал действий и исключения.
"""
import os
import re
import threading
import unicodedata
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import func, select, text, update
from sqlalchemy.orm import Session

from echo_api import attempts, client_rows, crypto, shown_version
from echo_api import auth_service as svc
from echo_api.models import AppUser, AuditLog, Client, Site, WpCredential, now
from echo_api.publishing import wp_sections
from echo_api.publishing.wordpress import WordPressAdapter, WordPressCredentials

PROVIDER = "wordpress"
CHECK_INTERVAL = 10  # секунд между обращениями к сайту клиента (сохранение, проверка, отключение)
# запрос кабинета ждет сайт клиента в потоке API: один общий срок на все вызовы проверки (как у пробы сайта) и не больше
# MAX_PARALLEL проверок на процесс, а у одного клиента одна, остальным 503 busy (медленный сайт не занимает ни потоки
# API, ни проверки других клиентов). Отзыв пароля проверок не ждет: у него свои места.
CABINET_DEADLINE = 25.0
MAX_PARALLEL = 4


class Busy(Exception):
    """Мест нет или у этого клиента вызов уже идет: ответ 503 busy, к сайту не обращались."""


class Places:
    """Места для обращений к сайтам клиентов в этом процессе: не больше limit сразу и не больше each на клиента."""

    def __init__(self, limit: int, each: int = 1):
        self._limit, self._each, self._lock = limit, each, threading.Lock()
        self._taken: list = []

    @contextmanager
    def take(self, client_id):
        with self._lock:
            if self._taken.count(client_id) >= self._each or len(self._taken) >= self._limit:
                raise Busy()
            self._taken.append(client_id)
        try:
            yield
        finally:
            with self._lock:
                self._taken.remove(client_id)


CHECKS = Places(MAX_PARALLEL)
# отказ в отзыве оставил бы пароль на сайте: второй отзыв клиента не ждет зависшего первого
REVOKES = Places(MAX_PARALLEL, each=2)
APP_PASSWORD_RE = re.compile(r"[A-Za-z0-9]{24}")  # только fullmatch: «$» пропустил бы перевод строки в конце
USERNAME_BAD = frozenset({"Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp"})  # управляющие, невидимые, смена направления
PATH_RE = re.compile(r"^(/[A-Za-z0-9_~-][A-Za-z0-9._~-]{0,39}){0,3}$")  # без «.» и «..» в начале части
# проблемы проверки, после которых доступ не годится до действия клиента (при повторной проверке: needs_action)
PERMANENT = frozenset({"credentials", "not_logged_in", "excessive_rights", "insufficient_rights", "forbidden",
                       "rest_disabled", "redirect", "url", "tls", "not_app_password"})
LOST = frozenset({"credentials", "not_logged_in"})  # WordPress не узнал сохраненный пароль (`mark_lost`)
# временные: сеть, имя, неожиданный ответ; статус не меняется, клиенту показывается итог проверки
TEMPORARY = frozenset({"network", "resolve", "unexpected"})
# итоги проверки, при которых выданный кнопкой «Разрешить» пароль на сайте отзывать нечем или незачем (неверный пароль,
# не пароль приложения, адрес закрыт): остальные исходы без сохранения отзывают пароль на сайте (best effort)
NO_REVOKE = frozenset({"credentials", "not_app_password", "url"})


class InputError(ValueError):
    """Ввод клиента не годится; code для кабинета: bad_input, not_app_password_format, url."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class CheckResult:
    """Итог проверки доступа на сайте. problem None: доступ годится."""
    problem: str | None
    can_reconcile: bool = False
    can_retire: bool = False
    app_password_uuid: str | None = None
    sections: list | None = None  # разделы сайта (wp_sections.parse); None: не прочитали, доступ все равно годится


def normalize_password(raw: str) -> str:
    """Пароль приложения без пробелов. Не 24 буквы и цифры: InputError (основной пароль не принимаем)."""
    value = re.sub(r"[ \t]", "", raw or "")
    if not APP_PASSWORD_RE.fullmatch(value):
        raise InputError("not_app_password_format")
    return value


def normalize_username(raw: str) -> str:
    raw = raw or ""
    if any(unicodedata.category(ch) in USERNAME_BAD for ch in raw):  # до strip: он молча срезал бы U+0085
        raise InputError("bad_input")
    value = raw.strip()
    if not 1 <= len(value) <= 60 or ":" in value:  # «:» ломает Basic-авторизацию
        raise InputError("bad_input")
    return value


def wp_url(site_url: str, path: str = "") -> str:
    """Адрес WordPress: сайт клиента из кабинета (https://хост) и необязательный подкаталог (/blog)."""
    path = (path or "").strip().rstrip("/")
    if not PATH_RE.match(path):
        raise InputError("url")
    parts = urlsplit(site_url)
    if parts.scheme != "https" or not parts.hostname or parts.path not in ("", "/"):
        raise InputError("url")
    return "https://%s%s" % (parts.hostname, path)


def same_site(wp_site_url: str | None, site_url: str) -> bool:
    """Доступ относится к сайту: тот же хост, что у сайта клиента в кабинете (подкаталог не важен)."""
    try:
        a, b = urlsplit(wp_site_url or ""), urlsplit(site_url or "")
    except ValueError:  # адрес из запроса, не из базы: «https://[bad»
        return False
    return bool(a.hostname) and a.scheme == b.scheme == "https" and a.hostname == b.hostname


class Checker:
    """Проверка на сайте клиента. Тесты подменяют adapter_factory (поддельный WordPress).

    Все вызовы одной проверки укладываются в CABINET_DEADLINE. client_id: чей сайт, по нему считаются места."""

    def __init__(self, adapter_factory=None):
        self._factory = adapter_factory or self._real

    @staticmethod
    def _real(creds):
        # секрет ключа повтора здесь не нужен (только чтение прав и отзыв пароля) и сюда не передается (решение 1906):
        # случайный секрет на один вызов, записи этим адаптером не создаются
        return WordPressAdapter(creds, marker_secret=os.urandom(32))

    def _adapter(self, creds):
        try:
            return self._factory(creds)
        except ValueError:
            return None

    def check(self, client_id, creds: WordPressCredentials) -> CheckResult:
        """Busy, если места нет."""
        with CHECKS.take(client_id):
            return self._check(creds)

    def _check(self, creds):
        adapter = self._adapter(creds)
        if adapter is None:
            return CheckResult("url")
        with adapter:
            deadline = adapter.deadline_in(CABINET_DEADLINE)
            report = adapter.check_access(deadline=deadline)
            if not report.ok:
                return CheckResult(report.problem or "unexpected")
            if not report.can_publish:
                return CheckResult("insufficient_rights")
            kind, uuid = adapter.introspect(deadline=deadline)
            if kind == "not_app_password":
                return CheckResult("not_app_password")
            sections = adapter.sections(deadline=deadline)
        return CheckResult(None, can_reconcile=report.can_reconcile, can_retire=report.can_retire,
                           app_password_uuid=uuid, sections=sections)

    def find_authorize(self, client_id, site_url: str, plugin: bool = False) -> tuple[str | None, str | None]:
        """Адрес страницы «Разрешить» на сайте клиента без пароля: (адрес или None, problem). Busy, если места нет.
        Адрес не проверен на хост и путь: проверяет wp_authorize.valid_endpoint."""
        with CHECKS.take(client_id):
            adapter = self._adapter(WordPressCredentials(site_url, "echo", ""))
            if adapter is None:
                return None, "url"
            with adapter:
                return adapter.find_authorize(deadline=adapter.deadline_in(CABINET_DEADLINE), plugin=plugin)

    def discard(self, client_id, creds: WordPressCredentials) -> bool:
        """Пароль приложения не годится (лишние или недостаточные права): удалить его на сайте, чтобы он не висел там
        без нашего ведома. Только по подтверждению WordPress, что вход шел паролем приложения. Места нет или любой
        сбой: False (клиент удаляет приложение «Echo AI» в профиле сам, кабинет об этом говорит)."""
        try:
            with REVOKES.take(client_id):
                adapter = self._adapter(creds)
                if adapter is None:
                    return False
                with adapter:
                    deadline = adapter.deadline_in(CABINET_DEADLINE)
                    kind, uuid = adapter.introspect(deadline=deadline)
                    return kind == "app_password" and adapter.revoke_app_password(uuid, deadline=deadline)
        except Exception:  # noqa: BLE001 - без цепочки: в ней запрос с паролем
            return False

    def revoke(self, client_id, creds: WordPressCredentials, uuid: str | None) -> bool:
        """Отзыв на сайте после стирания у нас. Места нет: не ждем, клиент отзывает пароль в профиле сам."""
        if not uuid:
            return False
        try:
            with REVOKES.take(client_id):
                adapter = self._adapter(creds)
                if adapter is None:
                    return False
                with adapter:
                    return adapter.revoke_app_password(uuid, deadline=adapter.deadline_in(CABINET_DEADLINE))
        except Busy:
            return False


def get_checker() -> Checker:
    return Checker()


def _aad_field(site_url: str, username: str) -> str:
    """Логин WordPress может содержать «|», поэтому в адресе он экранирован: иначе две разные пары (адрес, логин)
    дали бы одну привязку. В принятых адресах нет ни «|», ни «%»: сохраненные пароли читаются как прежде."""
    return "app_password|%s|%s" % (site_url.replace("%", "%25").replace("|", "%7C"), username)


def _encrypt(client_id, site_url, username, password) -> bytes:
    return crypto.encrypt(password, client_id, PROVIDER, _aad_field(site_url, username))


def _decrypt(row: WpCredential) -> str:
    return crypto.decrypt(row.app_password_enc, row.client_id, PROVIDER, _aad_field(row.site_url, row.username))


def get(db: Session, client_id, lock: bool = False) -> WpCredential | None:
    if not lock:
        return client_rows.one(db, WpCredential, client_id)
    return db.scalar(select(WpCredential).where(WpCredential.client_id == client_id).with_for_update()
                     .execution_options(populate_existing=True))


def site_of(db: Session, client_id) -> Site | None:
    return db.scalar(select(Site).where(Site.client_id == client_id))


def learn_engine(site: Site | None) -> dict:
    """WordPress принял доступ, значит, сайт на нем: неизвестный движок записываем сами (№1206), иначе публикатор
    ждет ответа, который мы уже знаем. Движок, который назвал человек, не трогаем. Строка site заблокирована вызывающим,
    commit за ним. Возвращает добавку к записи журнала."""
    if site is None or site.engine != "unknown":
        return {}
    site.engine, site.updated_at = "wordpress", now()
    return {"engine_set": True}


def begin_attempt(db: Session, client_id) -> int:
    """Номер попытки без учета частоты обращений (`attempts`)."""
    attempts.ensure(db, WpCredential, client_id, get(db, client_id))
    return attempts.start(db, WpCredential, client_id)


def allow_call(db: Session, client_id) -> int:
    """Одно обращение к сайту клиента в CHECK_INTERVAL секунд: номер попытки (`attempts`) или 0, если рано.
    Строки нет: создается пустая (статус revoked)."""
    attempts.ensure(db, WpCredential, client_id, get(db, client_id))
    return attempts.start(
        db, WpCredential, client_id,
        (WpCredential.last_check_at.is_(None))
        | (WpCredential.last_check_at < func.now() - text("interval '%d seconds'" % CHECK_INTERVAL)),
        last_check_at=func.now())


def _audit(db: Session, client_id, user_id, action: str, **detail) -> None:
    """Журнал клиента: без логина, адреса и пароля."""
    db.add(AuditLog(client_id=client_id, actor_user_id=user_id, actor_role="client", action=action, detail=detail))


def audit_authorize(db: Session, client_id, user_id, result: str) -> None:
    """Итог возврата с кнопки «Разрешить», кроме успеха (его пишет save): только код результата,
    без логина, адреса и пароля."""
    _audit(db, client_id, user_id, "wordpress.authorize", result=result)
    db.commit()


class SiteChanged(Exception):
    """Сайт клиента сменили, пока шла проверка: проверенный доступ относится к прежнему хосту и не сохраняется."""


class OwnerChanged(SiteChanged):
    """Проект передали другому сотруднику, пока шла проверка: доступ прежнего не сохраняется."""


class Superseded(Exception):
    """Пока шла проверка, доступ заменили, отключили или сменили сайт: более ранняя попытка не сохраняется."""


class LinkClosed(Exception):
    """Подключение по ссылке не сохраняется: ссылка больше не действует или доступ уже есть."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


NO_SECTION: dict[str, Any] = {"section_id": None, "section_name": None, "section_source": None, "sections": None}


def _section_values(row: WpCredential, found: list | None, fresh: bool) -> dict:
    """Что записать о разделе для статей после удачной проверки (строка заблокирована). found: разделы с сайта.
    fresh: новое подключение, раздел ищем сами. Прежнему подключению, где раздел не выбирали (source NULL), и выбору
    сотрудника решение не меняем; найденный нами раздел ищем заново, только если его на сайте больше нет."""
    values: dict[str, Any] = {**NO_SECTION, "section_source": "auto"} if fresh else {}
    if found is None:
        return values
    shown = wp_sections.shown(found)
    values["sections"] = shown
    source = values.get("section_source", row.section_source)
    current = values.get("section_id", row.section_id)
    known = {s["id"]: s["name"] for s in shown}
    if source == "auto" and current not in known and (current is None or len(found) < wp_sections.LIMIT):
        current = wp_sections.pick(found)
        values["section_id"] = current
    if current in known:
        values["section_name"] = known[current]
    elif current is None:
        values["section_name"] = None
    return values


def set_section(db: Session, client_id, user_id, section_id: int | None, expected: str | None = None) -> WpCredential:
    """Сотрудник выбрал раздел для статей из списка, прочитанного на последней проверке. None: рубрика по умолчанию
    сайта. На сайт не ходим: есть ли раздел, публикатор проверяет перед каждой записью."""
    _lock_client(db, client_id, user_id)
    row = get(db, client_id, lock=True)
    if row is None or row.status == "revoked":
        db.rollback()
        raise ConnectError("not_connected", 409)
    shown_version.check(db, row, expected)
    known = {s["id"]: s["name"] for s in row.sections or []}
    if section_id is not None and section_id not in known:
        db.rollback()
        raise ConnectError("section_unknown", 422)
    row.section_id, row.section_name = section_id, known.get(section_id)
    row.section_source, row.updated_at = "manual", now()
    _audit(db, client_id, user_id, "wordpress.section", section_id=section_id)
    db.commit()
    return row


def save(db: Session, client_id, user_id, site_url: str, username: str, password: str, result: CheckResult, *,
         attempt: int | None = None, link_valid=None):
    """Сохранить проверенный доступ (result.problem is None). Заменяет прежний доступ клиента целиком.

    Порядок строк как в PUT /api/site: человек, клиент, site, затем wp_credential. Хост сверяется
    под блокировкой site: смена сайта либо закончилась до сверки (SiteChanged), либо ждет и потом сотрет этот доступ.
    attempt: номер попытки, взятый до обращения к сайту; доступ с тех пор меняли: Superseded. None: ждать было
    нечего, номер берется здесь же под блокировкой.
    link_valid(db): доступ дают по ссылке клиента (`access_site`): ссылка еще действует. Работающий доступ ссылка не
    заменяет."""
    if result.problem is not None:
        raise ValueError("сохраняется только проверенный доступ")
    if user_id is not None and not svc.lock_owner(db, user_id, client_id):
        db.rollback()
        raise OwnerChanged()
    if link_valid is not None and not link_valid(db):
        db.rollback()
        raise LinkClosed("invalid_link")
    if user_id is None:  # с человеком клиента уже взял lock_owner
        _lock_client(db, client_id)
    site = db.scalar(select(Site).where(Site.client_id == client_id).with_for_update()
                     .execution_options(populate_existing=True))
    if site is None or not same_site(site_url, site.url):
        db.rollback()
        raise SiteChanged()
    row = get(db, client_id, lock=True)
    if link_valid is not None and row is not None and row.status == "active":
        db.rollback()
        raise LinkClosed("already_connected")
    if row is not None and attempt is not None and attempt < row.changed_seq:
        db.rollback()
        raise Superseded()
    if row is None:
        row = WpCredential(client_id=client_id, status="revoked")
        db.add(row)
    if attempt is None:
        attempt = row.attempt_seq = (row.attempt_seq or 0) + 1
    replaced = row.status != "revoked"
    same_access = replaced and row.site_url == site_url and row.username == username
    for name, value in _section_values(row, result.sections, not replaced or row.site_url != site_url).items():
        setattr(row, name, value)
    row.site_url, row.username = site_url, username
    row.app_password_enc = _encrypt(client_id, site_url, username, password)
    row.app_password_uuid = result.app_password_uuid
    row.can_reconcile, row.can_retire = result.can_reconcile, result.can_retire
    row.status, row.reason = "active", None
    row.created_by = user_id
    row.created_at = row.updated_at = row.checked_at = now()
    row.revoked_at = None
    attempts.saved(row, attempt)
    _audit(db, client_id, user_id, "wordpress.connect", replaced=replaced, can_reconcile=result.can_reconcile,
           confirmed=result.app_password_uuid is not None, **({"by_link": True} if link_valid is not None else {}),
           **learn_engine(site))
    from echo_api import site_edit, site_setup  # они импортируют wp_credentials: импорт на месте, без цикла

    if not same_access:  # разрешение на старые записи давали прежнему доступу (Issue #1590)
        site_edit.on_access_changed(db, client_id, user_id, "access_changed")
    if link_valid is not None:
        site_setup.allow_plugin(db, client_id, user_id)
    site_setup.nudge(db, client_id)  # настройка сайта могла ждать доступа к WordPress (Issue #1207)
    db.commit()
    return row


class ConnectError(Exception):
    """Доступ не сохранен: code для кабинета (rate_limited, busy, код проверки, site_changed), status для ответа API."""

    def __init__(self, code: str, status: int = 422):
        super().__init__(code)
        self.code, self.status = code, status


def connect(db: Session, checker: Checker, client_id, user_id, url: str, username: str, password: str, *,
            limit: bool = True, issued: bool = False, link_valid=None, attempt: int | None = None):
    """Проверить доступ на сайте тестовым запросом и сохранить зашифрованным: общий путь ручного ввода (PUT) и кнопки
    «Разрешить» (callback). Непроверенный доступ не сохраняется, прежний остается как был. ConnectError при отказе.

    limit=False только у callback кнопки «Разрешить»: обращение к сайту клиента уже учтено в начале (allow_call при
    поиске страницы), а само возвращение возможно только по одноразовому state из этого начала, поэтому поток возвратов
    без новых начал невозможен. Иначе быстрый клиент, уложившийся в CHECK_INTERVAL, потерял бы выданный пароль.
    issued=True: пароль только что выдан WordPress по кнопке «Разрешить» и без сохранения не должен остаться на сайте:
    при любом исходе, кроме сохранения (занято, сеть, права, смена сайта, сбой хранилища), он отзывается там же;
    после сохранения отзывается прежний пароль приложения этого клиента (каждый вход создает новый пароль). Отзыв
    best effort: его сбой наружу не идет и исход не меняет.
    attempt: номер попытки из начала подключения (у кнопки «Разрешить» он в state). None: попытка начинается здесь.
    Права «Автор» и ниже, пароль приложения (introspect) и статусы те же, что у ручного ввода."""
    if limit:
        attempt = allow_call(db, client_id)
        if not attempt:
            raise ConnectError("rate_limited", 429)
    elif attempt is None:
        attempt = begin_attempt(db, client_id)
    creds = WordPressCredentials(url, username, password)

    def drop():
        if issued:
            checker.discard(client_id, creds)

    try:
        result = checker.check(client_id, creds)
    except Busy:
        drop()
        raise ConnectError("busy", 503) from None
    except Exception:
        drop()
        raise
    if result.problem is not None:
        if result.problem not in NO_REVOKE:
            drop()
        raise ConnectError(result.problem)
    try:  # сайт могли сменить, пока шла проверка: сохраняется только доступ к текущему сайту (сверка под блокировкой)
        old = _previous(db, client_id) if issued else None  # сбой базы здесь тоже отзывает выданный пароль (drop)
        row = save(db, client_id, user_id, url, username, password, result, attempt=attempt, link_valid=link_valid)
    except OwnerChanged:
        drop()
        raise ConnectError("owner_only", 403) from None
    except SiteChanged:
        drop()
        raise ConnectError("site_changed", 409) from None
    except Superseded:
        drop()
        raise ConnectError("superseded", 409) from None
    except LinkClosed as e:
        drop()
        raise ConnectError(e.code, 409) from None
    except Exception:
        drop()
        raise
    if old is not None and old[1] != row.app_password_uuid:
        try:
            checker.revoke(client_id, old[0], old[1])
        except Exception:  # noqa: BLE001 - новый доступ уже сохранен; прежний клиент удалит в профиле сам
            pass
    return row


def _previous(db: Session, client_id):
    """(доступ, uuid) действующего пароля приложения клиента до замены или None."""
    row = get(db, client_id)
    if row is None or row.status != "active" or not row.app_password_uuid:
        return None
    try:
        return credentials(row), row.app_password_uuid
    except crypto.CryptoError:
        return None


def credentials(row: WpCredential) -> WordPressCredentials:
    """Расшифрованный доступ строки. CryptoError: ключ не тот или строку подменили."""
    return WordPressCredentials(row.site_url, row.username, _decrypt(row))


def _lock_client(db: Session, client_id, user_id=None) -> None:
    """Перед блокировкой доступа: порядок как в PUT /api/site, человек, клиент и только потом доступ. Иначе запись в
    журнал (внешние ключи на человека и клиента) берет их наоборот, и две операции блокируют друг друга."""
    if user_id is not None:
        db.execute(select(AppUser.id).where(AppUser.id == user_id).with_for_update(read=True, key_share=True))
    db.execute(select(Client.id).where(Client.id == client_id).with_for_update(read=True, key_share=True))


def record_check(db: Session, row: WpCredential, used: bytes, result: CheckResult, user_id,
                 attempt: int) -> WpCredential:
    """Итог повторной проверки. Условный UPDATE: только если в строке все тот же пароль (used), иначе клиент
    успел заменить или отключить доступ, и итог проверки старого пароля к новой строке не относится. Итог проверки,
    начатой позже (attempt), тоже не затирается: в ответе остается то, что записано."""
    _lock_client(db, row.client_id, user_id)
    site = db.scalar(select(Site).where(Site.client_id == row.client_id).with_for_update()
                     .execution_options(populate_existing=True))  # до доступа: порядок как в save
    db.refresh(row, with_for_update=True)  # пока шла проверка, настройка могла снять доступ (`mark_lost`)
    values: dict[str, Any] = {"checked_at": now(), "updated_at": now()}
    if result.problem is None:
        values.update(status="active", reason=None, can_reconcile=result.can_reconcile, can_retire=result.can_retire,
                      **_section_values(row, result.sections, fresh=False))
        if result.app_password_uuid:
            values["app_password_uuid"] = result.app_password_uuid
    elif result.problem in PERMANENT:
        values.update(status="needs_action", reason=result.problem)
    if result.problem not in TEMPORARY:  # временный сбой ничего не доказал: ответ более ранней проверки еще годится
        values["checked_seq"] = attempt
    waited = row.status == "needs_action"  # до UPDATE: он меняет и загруженную строку
    done = db.execute(update(WpCredential)
                      .where(WpCredential.id == row.id, WpCredential.status != "revoked",
                             WpCredential.app_password_enc == used, WpCredential.checked_seq <= attempt)
                      .values(**values).returning(WpCredential.id)).first() is not None
    fits = done and result.problem is None and site is not None and same_site(row.site_url, site.url)
    _audit(db, row.client_id, user_id, "wordpress.check", problem=result.problem, **({} if done else {"stale": True}),
           **(learn_engine(site) if fits else {}))
    if result.problem is None and waited and done:  # доступ снова годится: настройка его ждала
        from echo_api import site_setup  # как в save: импорт на месте, без цикла

        site_setup.nudge(db, row.client_id)
    db.commit()
    db.refresh(row)
    return row


def mark_lost(db: Session, client_id, used: bytes, problem: str) -> bool:
    """Сайт отказал сохраненному паролю, и это подтверждено (`LOST`): доступ ждет действия клиента. False: пароль тем
    временем заменили или доступ отключили, отказ относился к прежнему."""
    if problem not in LOST:
        raise ValueError("не потеря доступа")
    _lock_client(db, client_id)
    done = db.execute(update(WpCredential)
                      .where(WpCredential.client_id == client_id, WpCredential.status == "active",
                             WpCredential.app_password_enc == used)
                      .values(status="needs_action", reason=problem, checked_at=now(), updated_at=now(),
                              **attempts.refused(WpCredential))
                      .returning(WpCredential.id)).first() is not None
    if done:
        db.add(AuditLog(client_id=client_id, actor_role="system", action="wordpress.lost", detail={"problem": problem}))
    db.commit()
    return done


def recheck(db: Session, checker: Checker, client_id, user_id) -> tuple[WpCredential, str | None]:
    """Повторная проверка сохраненного доступа (кнопка «Проверить»; та же логика у единого статуса подключения).
    ConnectError: not_connected 409, rate_limited 429, reconnect_needed 409 (пароль не читается), busy 503;
    KeyUnavailable идет наружу. Второе значение: код временного сбоя (доступ не проверен, статус прежний) или None."""
    row = get(db, client_id)
    if row is None or row.status == "revoked":
        raise ConnectError("not_connected", 409)
    attempt = allow_call(db, client_id)
    if not attempt:
        raise ConnectError("rate_limited", 429)
    db.refresh(row)
    if row.status == "revoked":
        raise ConnectError("not_connected", 409)
    used = row.app_password_enc
    try:
        creds = credentials(row)
    except crypto.KeyUnavailable:
        raise
    except crypto.CryptoError:
        raise ConnectError("reconnect_needed", 409) from None
    try:
        result = checker.check(client_id, creds)
    except Busy:
        raise ConnectError("busy", 503) from None
    transient = result.problem if result.problem not in PERMANENT else None
    return record_check(db, row, used, result, user_id, attempt), transient


def revoke(db: Session, client_id, user_id, reason: str = "client", expected: str | None = None):
    """Стереть доступ у нас. Возвращает (доступ до стирания, uuid) для отзыва на сайте или None, если стирать нечего.
    Один условный UPDATE ... RETURNING по строке в базе, не по объекту в памяти.
    expected: версия с экрана (shown_version); доступ уже другой: Changed, ничего не стерто.
    Проект передали другому, пока запрос ждал: OwnerChanged. user_id None: удаление данных, человека нет."""
    from echo_api import site_edit  # site_edit -> wp_credentials: импорт на месте, без цикла

    if user_id is None:
        _lock_client(db, client_id)
    elif not svc.lock_owner(db, user_id, client_id):
        db.rollback()
        raise OwnerChanged()
    # сайт до доступа: порядок как в save
    db.execute(select(Site.id).where(Site.client_id == client_id).with_for_update(read=True, key_share=True))
    row = get(db, client_id, lock=True)
    shown_version.check(db, row, expected)
    if row is None or row.status == "revoked":
        db.rollback()
        return None
    try:
        creds = credentials(row)
    except crypto.KeyUnavailable:
        db.rollback()
        raise
    except crypto.CryptoError:
        creds = None  # нечитаемый пароль все равно стираем, на сайте отозвать нечем
    uuid = row.app_password_uuid
    db.execute(update(WpCredential).where(WpCredential.id == row.id).values(
        status="revoked", reason=reason, site_url=None, username=None, app_password_enc=None,
        app_password_uuid=None, can_reconcile=False, can_retire=False, revoked_at=now(), updated_at=now(), **NO_SECTION,
        **attempts.changed(WpCredential)))
    _audit(db, client_id, user_id, "wordpress.disconnect", reason=reason)
    site_edit.on_access_changed(db, client_id, user_id, "access_changed")
    db.commit()
    return creds, uuid


def on_site_changed(db: Session, client_id, new_site_url: str, user_id) -> bool:
    """Адрес сайта в кабинете изменился (другой хост): доступ относится к прежнему сайту и стирается.
    Без commit: вызывающий сохраняет сайт и стирание в одной транзакции. Возвращает True, если стерт."""
    row = get(db, client_id, lock=True)
    site = site_of(db, client_id)
    if row is None:
        return False
    if row.status == "revoked" or same_site(row.site_url, new_site_url):
        if site is not None and not same_site(site.url, new_site_url):  # начатое для прежнего адреса не сохраняется
            db.execute(update(WpCredential).where(WpCredential.id == row.id).values(**attempts.changed(WpCredential)))
        return False
    db.execute(update(WpCredential).where(WpCredential.id == row.id).values(
        status="revoked", reason="site_changed", site_url=None, username=None, app_password_enc=None,
        app_password_uuid=None, can_reconcile=False, can_retire=False, revoked_at=now(), updated_at=now(), **NO_SECTION,
        **attempts.changed(WpCredential)))
    _audit(db, client_id, user_id, "wordpress.disconnect", reason="site_changed")
    return True


def works(db: Session, client_id) -> bool:
    """Доступ действует. Без сверки адреса: доступ к другому сайту уже стер `on_site_changed`."""
    row = get(db, client_id)
    return row is not None and row.status == "active"


def load(db: Session, client_id) -> tuple[WordPressCredentials, bool, int | None] | None:
    """Для публикатора: (доступ, можно ли сверять автоматически, раздел для статей) только у действующего доступа к
    текущему сайту клиента, иначе None. Раздел из той же строки, что доступ: второе чтение застало бы другой сайт.
    CryptoError и KeyUnavailable идут наружу (сбой ключа не выдается за «нет доступа»)."""
    row = get(db, client_id)
    site = site_of(db, client_id)
    if row is None or row.status != "active" or site is None or not same_site(row.site_url, site.url):
        return None
    return credentials(row), row.can_reconcile, row.section_id


STATUS_VIEW = {"active": "connected", "needs_action": "action_required", "revoked": "revoked"}


def _iso(value):
    if value is None:
        return None
    return (value if value.tzinfo else value.replace(tzinfo=now().tzinfo)).isoformat()


def view(row: WpCredential | None) -> dict:
    """Форма как WordPressAccess в web/src/api/types.ts. Пароля и его шифртекста нет."""
    if row is None or (row.status == "revoked" and row.revoked_at is None):
        return {"status": "not_connected", "site_url": None, "username": None, "can_reconcile": False,
                "can_retire": False,
                "app_password_confirmed": False, "reason": None, "checked_at": None, "updated_at": None,
                "section": {"source": None, "id": None, "name": None}, "sections": None}
    return {
        "status": STATUS_VIEW[row.status],
        "version": shown_version.of(row),
        "site_url": row.site_url,
        "username": row.username,
        "can_reconcile": bool(row.can_reconcile) and row.status != "revoked",
        "can_retire": bool(row.can_retire) and row.status != "revoked",
        "app_password_confirmed": row.app_password_uuid is not None,
        "reason": row.reason,
        "checked_at": _iso(row.checked_at),
        "updated_at": _iso(row.updated_at),
        "section": {"source": row.section_source, "id": row.section_id, "name": row.section_name},
        "sections": row.sections,
    }


def rewrap_all(db: Session) -> tuple[int, int]:
    """После смены TOKEN_ENC_KEY: перешифровать пароли приложений новым ключом (как connections.rewrap_all)."""
    rows = select(WpCredential).where(WpCredential.app_password_enc.is_not(None))
    return crypto.rewrap_rows(db, rows, lambda row: [
        ("app_password_enc", row.client_id, PROVIDER, _aad_field(row.site_url, row.username))])
