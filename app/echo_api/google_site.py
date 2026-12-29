"""Добавление сайта клиента в Google Search Console за него (Issues #343, #357, docs/SITE-SETUP.md, раздел 10).

Google подключен, а сайта в аккаунте нет: сервер сам берет код подтверждения, ставит его на WordPress через плагин
Echo AI (на других сайтах его вставляет тот, кто ведет сайт), просит Google проверить и добавляет сайт в Search
Console. Дальше сайт выбирается в проекте и первые числа собираются сами.

Правила:
- Работает только при ECHO_GOOGLE_SITE_ADD=on и только с доступом, где выданы оба права (`google_oauth.can_add`): их
  просит лишь кнопка, у которой об этом сказано, поэтому выданные права и есть согласие. Доступ по ссылке: еще и
  `write_consent_at`, а если связь аккаунта с сайтом не доказана, сначала сотрудник подтверждает, что это аккаунт
  клиента. Подтвердивший сайт становится его владельцем в Google, поэтому чужой аккаунт допустить нельзя.
- На сайт пишем только через плагин. Доступ дан по ссылке: нужно согласие сотрудника на запись через плагин
  (`site_setup`, install_wordpress), иначе показываем код для ручной установки. Чужое значение не заменяем.
- Перед каждой записью (`_guard`) перечитываются аренда, подключение, адрес сайта, остановка клиента, выключатель и
  запрет после восстановления базы.
- Все три вызова Google можно повторять: исход прошлого не важен, следующий проход начинает со списка сайтов.
- Ничего не удаляем: ни сайт в Search Console, ни владельцев. GA4 не создаем и не ставим (решения 802 и 1044).
Журнал службы: id клиента и короткие коды, без адресов, кодов подтверждения и ответов Google."""
import logging
import os
import uuid
from datetime import timedelta
from urllib.parse import urlsplit

from sqlalchemy import delete, func, or_, select, text, update
from sqlalchemy.orm import Session

from echo_api import (
    access_invites,
    auth_service,
    connections,
    crypto,
    first_collect,
    job_health,
    service_hold,
    shown_version,
    site_check,
    site_setup,
    wp_credentials,
)
from echo_api import google_oauth as go
from echo_api import yandex_oauth as y
from echo_api.google_api import MAX_ITEMS, TAG_RE, ApiError, gsc_exact, gsc_order, gsc_part
from echo_api.models import AuditLog, GoogleSite, Site, SiteSetup, now
from echo_api.publishing import restore_guard
from echo_api.publishing.wordpress import EditError, WordPressAdapter
from echo_api.yandex_api import host_of

log = logging.getLogger("echo_api.google_site")
passes = job_health.Passes()  # итоги проходов для `job_health`

LEASE = timedelta(minutes=10)  # проход: проба до 33 с, до пяти вызовов Google по 20 с, WordPress до 100 с
DEADLINE = timedelta(days=30)
DELAYS = (60, 120, 600, 1800, 3600, 3 * 3600, 6 * 3600, 12 * 3600, 24 * 3600)  # секунд до следующей проверки
HELD_DELAY = timedelta(hours=6)
CHECK_INTERVAL = 30  # секунд между нажатиями «Проверить сейчас»
BLIND = 3  # столько раз ждем, что сайт ответит, дальше берем адрес из проекта
BATCH = 20
NO_PLUGIN = {"not_found": "install_plugin", "forbidden": "allow_plugin"}
MANUAL = ("install_code", "code_not_visible", "install_plugin", "allow_plugin", "plugin_other_value", "plugin_blocked",
          "reconnect_wordpress")  # код можно поставить руками, показываем его


class Stopped(Exception):
    """Дальше писать нельзя: подключение, сайт или аренда уже другие, клиент остановлен либо выключатель снят."""


class Need(Exception):
    """Дальше нужен человек. code: что показать."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


class Later(Exception):
    """Временный сбой: повторим сами."""


class Deps:
    """Внешние вызовы. Тесты подменяют."""

    @staticmethod
    def factory():
        from echo_api.database import session_factory

        return session_factory()

    @staticmethod
    def google():
        from echo_api.google_api import GoogleApi

        return go.GoogleGateway(), GoogleApi()

    @staticmethod
    def probe(url: str) -> dict:
        return site_check.run_probe(url)

    @staticmethod
    def wordpress(creds):
        return WordPressAdapter(creds, marker_secret=os.urandom(32))

    @staticmethod
    def collect(client_id) -> None:
        first_collect.safely(client_id, first_collect.GOOGLE)


_deps = Deps()


def get_deps():
    return _deps


def tag_html(value: str) -> str:
    return '<meta name="google-site-verification" content="%s" />' % value


def _row(db: Session, client_id, lock: bool = False) -> GoogleSite | None:
    query = select(GoogleSite).where(GoogleSite.client_id == client_id)
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    return db.scalar(query)


def _current(db: Session, client_id, conn, host: str) -> GoogleSite | None:
    """Строка нынешнего сайта и нынешнего подключения: прежняя ничего не говорит о них."""
    row = _row(db, client_id)
    return row if row is not None and row.host == host and row.conn_version == shown_version.of(conn) else None


def _allowed(conn, host: str) -> bool:
    """Разрешил ли тот, кто дал доступ, добавить именно этот сайт."""
    if conn is None or conn.status != "active" or not go.can_add(conn.scopes):
        return False
    return not conn.delegated_domain or (conn.write_consent_at is not None and conn.delegated_domain == host)


def _doubted(db: Session, conn) -> bool:
    """Доступ дан по ссылке, а связи аккаунта с сайтом мы не увидели."""
    return bool(conn.delegated_domain) and access_invites.doubted(db, conn.client_id, connections.GOOGLE)


def current_tag(db: Session, client_id, site_url: str) -> str:
    """Значение метатега google-site-verification для нынешнего сайта (его же берет блог клиента, Issue #499).

    Уходит только с отключением Google (решение 1793) и сменой адреса сайта: подтверждение в Google держится, пока
    метатег на месте, поэтому ни истекший вход, ни новое добавление его не убирают. Полученный заново код заменяет
    прежний. Пусто: кода нет, Google отключен, сайт другой."""
    host = host_of(site_url)
    conn = connections.get(db, client_id, provider=connections.GOOGLE)
    row = _row(db, client_id) if shown_version.of(conn) else None  # None: Google отключен
    if row is None or row.host != host:
        return ""
    return row.tag if row.tag and TAG_RE.fullmatch(row.tag) else ""


# ---------- запуск ----------

def wanted(db: Session, client_id) -> bool:
    """Просить ли у Google права добавить сайт: выключатель включен, сайт задан, а ресурс Search Console не выбран."""
    return go.add_enabled() and db.scalar(select(Site.id).where(
        Site.client_id == client_id, Site.gsc_site_url.is_(None))) is not None


def arm(db: Session, client_id, user_id) -> bool:
    """Начать, если Google подключен с нужными правами, а сайт Search Console не выбран. Вызывается после каждого
    подключения Google и кнопкой. Подключение другое: прежний код и подтверждение аккаунта к нему не относятся.
    Фиксирует транзакцию. False: начинать нечего или нельзя."""
    site_setup._lock_people(db, client_id, user_id)
    conn = connections.get(db, client_id, lock=True, provider=connections.GOOGLE)
    site = db.scalar(select(Site).where(Site.client_id == client_id).with_for_update()
                     .execution_options(populate_existing=True))
    host = (host_of(site.url) or "") if site is not None else ""
    row = _row(db, client_id, lock=True)
    if not (go.add_enabled() and site is not None and site.gsc_site_url is None and _allowed(conn, host)):
        # проход мог идти с прежним доступом: незаконченное к новому не относится. Строку не удаляем: в ней код,
        # который несет блог клиента (current_tag)
        if row is not None and row.status == "active" and row.conn_version != shown_version.of(conn):
            row.status, row.next_at, row.lease_token, row.lease_until = "expired", None, None, None
        db.commit()
        return False
    version, moment = shown_version.of(conn) or "", now()
    if row is None:
        row = GoogleSite(site_id=site.id, client_id=client_id, host=host, conn_version=version)
        db.add(row)
    if row.host != host or row.conn_version != version:
        # без property_url проход спросит свой код; до тех пор блог несет прежний (решение 1793)
        if row.host != host:
            row.tag = None
        row.host, row.conn_version, row.account_checked = host, version, False
        row.property_url, row.url_seen = None, False
        row.lease_token = row.lease_until = None  # идущий проход начат с другим доступом: его код сюда не относится
    row.status, row.need, row.checks = "active", None, 0
    row.started_by, row.next_at, row.deadline_at, row.updated_at = user_id, moment, moment + DEADLINE, moment
    db.commit()
    return True


def after_connect(db: Session, client_id, user_id, runner=None, deps=None) -> None:
    """Сразу после подключения Google. Не бросает: доступ уже сохранен, сбой здесь его не отменяет."""
    try:
        if arm(db, client_id, user_id):
            submit(client_id, runner, deps)
    except Exception as e:  # noqa: BLE001
        db.rollback()
        log.warning("добавление сайта клиента %s в Google не начато (%s)", client_id, type(e).__name__)


def submit(client_id, runner=None, deps=None) -> None:
    """Проход в потоке настройки сайта. Не бросает: остальное досмотрит обход."""
    try:
        (runner or site_setup.get_runner()).submit(lambda: run(client_id, deps))
    except Exception as e:  # noqa: BLE001 - служба останавливается
        log.warning("добавление сайта клиента %s не поставлено (%s)", client_id, type(e).__name__)


class Refused(Exception):
    """Запрос кабинета отклонен."""

    def __init__(self, code: str, status: int = 409, retry_after: int | None = None):
        super().__init__(code)
        self.code, self.status, self.retry_after = code, status, retry_after


def check_now(db: Session, client_id, user_id) -> None:
    """«Проверить сейчас» и повторный запуск после остановки. Не чаще CHECK_INTERVAL."""
    if restore_guard.outbound_block(db) is not None:  # прохода не будет, ждать итога нечего
        raise Refused("restore_hold")
    row = _row(db, client_id)
    current = shown_version.of(connections.get(db, client_id, provider=connections.GOOGLE))
    # подключение другое, а запуск после него не дошел (служба перезапустилась): начинаем с нынешним, ниже
    if row is not None and row.status == "active" and row.conn_version == current:
        if service_hold.is_held(db, client_id):  # прохода не будет, ждать итога нечего
            raise Refused("service_hold")
        fresh = db.execute(update(GoogleSite).where(
            GoogleSite.site_id == row.site_id, GoogleSite.status == "active",
            or_(GoogleSite.checked_at.is_(None), GoogleSite.checked_at <= func.now() - _seconds(CHECK_INTERVAL)))
            .values(next_at=func.now(), checks=0, started_by=user_id).returning(GoogleSite.site_id)).first()
        db.commit()
        if fresh is None:
            raise Refused("rate_limited", 429, CHECK_INTERVAL)
        return
    db.rollback()
    if service_hold.is_held(db, client_id):
        raise Refused("service_hold")
    if not arm(db, client_id, user_id):
        raise Refused("not_available")


def confirm_account(db: Session, client_id, user_id, version: str) -> None:
    """Сотрудник спросил клиента: доступ дал он сам. Слово относится только к подключению, которое было на экране."""
    site_setup._lock_people(db, client_id, user_id)
    conn = connections.get(db, client_id, lock=True, provider=connections.GOOGLE)
    row = _row(db, client_id, lock=True)
    if row is None or row.status != "active" or row.conn_version != version or shown_version.of(conn) != version:
        db.rollback()
        raise Refused("connection_changed")
    row.account_checked, row.need, row.checks, row.next_at, row.updated_at = True, None, 0, now(), now()
    db.add(AuditLog(client_id=client_id, actor_user_id=user_id, actor_role="client",
                    action="google_site.account_checked"))
    db.commit()


# ---------- события (без commit: одна транзакция с вызвавшим) ----------

def nudge(db: Session, client_id) -> None:
    """Подключили WordPress или сохранили сайт: ближайший обход пройдет сразу."""
    db.execute(update(GoogleSite).where(GoogleSite.client_id == client_id, GoogleSite.status == "active")
               .values(next_at=func.now(), checks=0))


def on_site_changed(db: Session, client_id, new_url: str) -> None:
    db.execute(delete(GoogleSite).where(GoogleSite.client_id == client_id, GoogleSite.host != host_of(new_url)))


def forget(db: Session, client_id) -> None:
    """Google отключили или проект передали другому сотруднику: согласие и код больше не действуют."""
    db.execute(delete(GoogleSite).where(GoogleSite.client_id == client_id))


# ---------- проход ----------

def _seconds(value: int):
    return text("interval '%d seconds'" % value)


def run(client_id, deps=None) -> str:
    """Один проход. Возвращает короткий итог. Не бросает."""
    deps = deps or _deps
    try:
        current = _begin(client_id, deps)
    except Exception as e:  # noqa: BLE001
        log.error("добавление сайта клиента %s: проход не начат (%s)", client_id, type(e).__name__)
        passes.failed(e)
        return "error"
    if current is None:
        return "skipped"
    need = None
    try:
        current.work()
        passes.fine()
        return "done"
    except Need as e:
        need = e.code
        passes.fine()  # проход дошел до шага человека
    except Later as e:
        need = current.need  # прежняя причина еще в силе: сбой ее не отменяет
        if e.args:  # отказал сам Google, а не сайт клиента или плагин
            passes.failed(ApiError("unavailable"))
    except Stopped:
        current.release()
        return "stopped"
    except Exception as e:  # noqa: BLE001 - один клиент не роняет остальных
        log.error("добавление сайта клиента %s: ошибка %s", client_id, type(e).__name__)
        need = current.need
        passes.failed(e)
    try:
        current.wait(need)
    except Exception as e:  # noqa: BLE001 - база недоступна: аренда кончится сама
        log.error("добавление сайта клиента %s: итог не записан (%s)", client_id, type(e).__name__)
        return "error"
    return need or "later"


def _begin(client_id, deps) -> "Pass | None":
    if not go.add_enabled():
        return None
    with deps.factory()() as db:
        row = _row(db, client_id)
        if row is None or row.status != "active":
            return None
        if service_hold.is_held(db, client_id):
            row.next_at = now() + HELD_DELAY
            db.commit()
            return None
        if restore_guard.outbound_block(db) is not None:  # база из копии: наружу ничего, пока не решит человек
            row.next_at = now() + site_setup.RESTORE_DELAY
            db.commit()
            return None
        if row.deadline_at is None or row.deadline_at <= now():
            row.status, row.next_at = "expired", None
            db.commit()
            return None
        token, row_site = uuid.uuid4(), row.site_id
        taken = db.execute(update(GoogleSite).where(
            GoogleSite.site_id == row.site_id, GoogleSite.status == "active",
            or_(GoogleSite.lease_until.is_(None), GoogleSite.lease_until < func.now()))
            .values(lease_token=token, lease_until=func.now() + _seconds(int(LEASE.total_seconds())))).rowcount
        db.commit()
        if taken != 1:
            return None
        row = db.scalar(select(GoogleSite).where(GoogleSite.site_id == row_site, GoogleSite.lease_token == token)
                        .execution_options(populate_existing=True))
        return None if row is None else Pass(deps, row, token)


class Pass:
    def __init__(self, deps, row: GoogleSite, lease: uuid.UUID):
        self.deps, self.factory, self.lease = deps, deps.factory(), lease
        self.client_id, self.site_id, self.host = row.client_id, row.site_id, row.host
        self.version, self.user_id, self.checked = row.conn_version, row.started_by, row.account_checked
        self.url, self.seen, self.tag, self.need = row.property_url, row.url_seen, row.tag, row.need
        self.checks, self.next_at = row.checks, row.next_at
        self.token, self.used = "", b""
        self.gateway, self.api = deps.google()

    # --- служебное ---

    def _conn(self, db: Session):
        """Подключение, с которым начат проход. Оно уже другое: Stopped."""
        conn = connections.get(db, self.client_id, provider=connections.GOOGLE)
        if not go.add_enabled() or shown_version.of(conn) != self.version:
            raise Stopped()
        if not _allowed(conn, self.host):  # то же подключение, но права урезаны или доступ больше не работает
            raise Need("grant" if conn is not None and conn.status == "active" else "reconnect")
        return conn

    def _guard(self) -> None:
        """Прямо перед записью: аренда наша, доступ и сайт те же, клиент не остановлен. Аренда продлевается."""
        with self.factory() as db:
            held = db.execute(update(GoogleSite).where(
                GoogleSite.site_id == self.site_id, GoogleSite.lease_token == self.lease,
                GoogleSite.status == "active", *self._mine())
                .values(lease_until=func.now() + _seconds(int(LEASE.total_seconds())))).rowcount
            db.commit()
            url = db.scalar(select(Site.url).where(Site.id == self.site_id, Site.client_id == self.client_id))
            if (held != 1 or host_of(url) != self.host or service_hold.is_held(db, self.client_id)
                    or restore_guard.outbound_block(db) is not None):
                raise Stopped()
            self._conn(db)
            self._owner(db)

    def _mine(self) -> tuple:
        """Строка того же сайта и того же доступа: код другого аккаунта в нее не пишем."""
        return GoogleSite.host == self.host, GoogleSite.conn_version == self.version

    def _owner(self, db: Session) -> None:
        """Тот, кто начал, все еще ведет проект. Иначе продолжит кнопкой тот, кто ведет его теперь."""
        ours = self.user_id is not None and auth_service.lock_owner(db, self.user_id, self.client_id)
        db.rollback()  # строки человека и клиента на время вызова Google не держим
        if not ours:
            raise Need("restart")

    def _keep(self, **values) -> None:
        with self.factory() as db:
            done = db.execute(update(GoogleSite).where(
                GoogleSite.site_id == self.site_id, GoogleSite.lease_token == self.lease, *self._mine())
                .values(**values)).rowcount
            db.commit()
        if done != 1:
            raise Stopped()

    def _audit(self, action: str) -> None:
        with self.factory() as db:
            db.add(AuditLog(client_id=self.client_id, actor_user_id=self.user_id, actor_role="system",
                            action="google_site." + action, detail={"host": self.host}))
            db.commit()

    def _open(self) -> None:
        with self.factory() as db:
            conn = self._conn(db)
            try:
                self.token, self.used = connections.access(db, conn, self.gateway)
            except connections.TemporaryError:
                raise Later("google") from None
            except crypto.KeyUnavailable:
                raise
            except (y.OAuthError, crypto.CryptoError):
                raise Need("reconnect") from None

    def _google(self, call, *args):
        """Вызов Google. Токен отвергнут: одно обновление и повтор (решение 45)."""
        try:
            return call(self.token, *args)
        except ApiError as e:
            if e.code != "token_rejected":
                raise self._why(e) from None
        with self.factory() as db:
            conn = self._conn(db)
            used = self.used
            try:
                self.token, self.used = connections.refresh(db, conn, self.gateway,
                                                            lambda c: c.access_token_enc == used)
            except connections.TemporaryError:
                raise Later("google") from None
            except crypto.KeyUnavailable:
                raise
            except (y.OAuthError, crypto.CryptoError):
                raise Need("reconnect") from None
        try:
            return call(self.token, *args)
        except ApiError as e:
            raise (Need("reconnect") if e.code == "token_rejected" else self._why(e)) from None

    @staticmethod
    def _why(e: ApiError) -> Exception:
        """app_unavailable: в проекте Google Cloud не включен нужный интерфейс, клиент тут ни при чем."""
        if e.rate or e.code in ("rate_limited", "unavailable"):
            return Later("google")
        return Need({"scope_missing": "grant", "app_unavailable": "app"}.get(e.code, "refused"))

    # --- шаги ---

    def work(self) -> None:
        with self.factory() as db:
            conn = self._conn(db)
            chosen = db.scalar(select(Site.gsc_site_url).where(Site.id == self.site_id))
            if chosen is not None:  # сайт тем временем выбрали: добавлять нечего
                return self._finish(None)
            if not self.checked and _doubted(db, conn):
                raise Need("check_account")
            by_link = bool(conn.delegated_domain)
            self._owner(db)
        self._open()
        sites = self._google(self.api.gsc_sites)
        mine = [s["site_url"] for s in sites if s["verified"] and self._own(s["site_url"])]
        if mine:
            return self._finish(min(mine, key=lambda s: gsc_order(s, self.url or "https://" + self.host)))
        if by_link and not self.checked and any(
                s["verified"] and gsc_exact(s["site_url"], "https://" + self.host) for s in sites):
            raise Need("check_account")  # права только на раздел сайта: владельцем всего сайта такой аккаунт не делаем
        if len(sites) >= MAX_ITEMS:  # список обрезан: сайт мог остаться за пределом
            raise Need("too_many")
        if self._address():
            self._guard()
            tag = self._google(self.api.gsc_verify_token, self.url)
            # адрес и код пишем вместе: строка с property_url значит «код получен с этим подключением»
            self._keep(property_url=self.url, url_seen=self.seen, tag=tag)
            self.tag = tag
        self._guard()
        if not self._google(self.api.gsc_verify_site, self.url):
            placed = self._place()
            self._guard()
            if not self._google(self.api.gsc_verify_site, self.url):
                # код только что поставлен: Google увидит его, когда обновится кэш сайта
                raise Need("install_code" if not placed else "waiting" if self.checks < BLIND else "code_not_visible")
        self._audit("verified")
        self._guard()
        self._google(self.api.gsc_add_site, self.url)
        self._audit("added")
        return self._finish(self.url)

    def _own(self, site_url: str) -> bool:
        return gsc_exact(site_url, "https://" + self.host) and not gsc_part(site_url)

    def _address(self) -> bool:
        """Адрес, на котором сайт открывается на самом деле: с www или без, http или https. Добавленный с другим именем
        сайт показывал бы в Search Console нули. True: кода для этого адреса еще нет, его надо спросить."""
        if self.url is not None and self.seen:
            return self.tag is None
        with self.factory() as db:
            url = db.scalar(select(Site.url).where(Site.id == self.site_id))
        final = None
        if site_check.try_acquire():
            try:
                view = self.deps.probe(url)
            finally:
                site_check.release()
            if view.get("status") == "ok" and host_of(view.get("final_url")) == self.host:
                final = view["final_url"]
        if final is None and self.url is not None:
            return self.tag is None  # адрес взят из проекта, и сайт по-прежнему не отвечает
        if final is None and self.checks < BLIND:
            raise Later()
        parts = urlsplit(final or url)
        found = "%s://%s/" % (parts.scheme, parts.netloc.lower())
        stale = found != self.url or self.tag is None  # код выдан для другого адреса или не выдан
        self.url, self.seen = found, final is not None
        if not stale:
            self._keep(url_seen=self.seen)
        return stale

    def _place(self) -> bool:
        """Поставить код через плагин WordPress. True: код в плагине есть. Need: что мешает или код ставит человек."""
        with self.factory() as db:
            site = site_setup.site_of(db, self.client_id)
            if site_setup.channel_of(db, self.client_id, site, site_check.last(db, self.client_id)) != "wordpress":
                raise Need("install_code")
            if not self._may_install(db):
                raise Need("install_code")
            row = wp_credentials.get(db, self.client_id)
            if row is None:
                raise Need("install_plugin")
            if row.status == "needs_action":
                raise Need("reconnect_wordpress")
            try:
                loaded = wp_credentials.load(db, self.client_id)
            except crypto.KeyUnavailable:
                raise
            except crypto.CryptoError:
                raise Need("reconnect_wordpress") from None
        if loaded is None:
            raise Need("install_plugin")
        try:
            adapter = self.deps.wordpress(loaded[0])
        except ValueError:
            raise Need("reconnect_wordpress") from None
        with adapter:
            try:
                state = adapter.connect_state()
                have = state["values"]
                if have["google_verification"] == self.tag:
                    return True
                if have["google_verification"]:
                    raise Need("plugin_other_value")
                if not state["can_write"]:
                    raise Need("allow_plugin")
                self._guard()
                want = {**have, "google_verification": self.tag}
                if adapter.connect_write(have, want)["values"] != want:
                    raise Later()
            except EditError as e:
                if e.code in NO_PLUGIN:
                    raise Need(NO_PLUGIN[e.code]) from None
                if e.code != "conflict" and not e.sent and self.checks >= BLIND:
                    raise Need("plugin_blocked") from None
                raise Later() from None  # что записалось, покажет чтение в следующем проходе
        self._audit("tag")
        return True

    def _may_install(self, db: Session) -> bool:
        """Согласие писать на сайт. Свой доступ: кнопка подключения. По ссылке: согласие сотрудника на настройку."""
        conn = self._conn(db)
        if not conn.delegated_domain:
            return True
        setup = db.get(SiteSetup, self.site_id)
        return (setup is not None and setup.host == self.host and setup.status != "off"
                and "install_wordpress" in setup.consent_actions)

    # --- итог ---

    def _finish(self, site_url: str | None) -> None:
        """Выбрать сайт в проекте. Порядок блокировок: человек и клиент, подключение, сайт, наша строка."""
        with self.factory() as db:
            if self.user_id is not None and not auth_service.lock_owner(db, self.user_id, self.client_id):
                db.rollback()
                raise Stopped()
            site_setup._lock_people(db, self.client_id, self.user_id)
            conn = connections.get(db, self.client_id, lock=True, provider=connections.GOOGLE)
            site = db.scalar(select(Site).where(Site.id == self.site_id).with_for_update()
                             .execution_options(populate_existing=True))
            row = db.scalar(select(GoogleSite).where(
                GoogleSite.site_id == self.site_id, GoogleSite.lease_token == self.lease).with_for_update()
                .execution_options(populate_existing=True))
            if (row is None or site is None or host_of(site.url) != self.host or conn is None
                    or shown_version.of(conn) != self.version):
                db.rollback()
                raise Stopped()
            fresh = site_url is not None and site.gsc_site_url is None
            if fresh:
                site.gsc_site_url, site.updated_at = site_url, now()
                db.add(AuditLog(client_id=self.client_id, actor_user_id=self.user_id, actor_role="system",
                                action="google_site.chosen", detail={"site": site_url}))
            row.status, row.need, row.next_at, row.checks = "done", None, None, 0
            row.lease_token = row.lease_until = None
            row.checked_at = row.updated_at = now()
            db.commit()
        if fresh:
            self.deps.collect(self.client_id)

    def wait(self, need: str | None) -> None:
        """Записать, чего ждем, и когда смотреть снова. Повод прийти раньше (nudge во время прохода) не теряется."""
        moment = now()
        delay = timedelta(seconds=DELAYS[min(self.checks, len(DELAYS) - 1)])
        with self.factory() as db:
            row = db.scalar(select(GoogleSite).where(
                GoogleSite.site_id == self.site_id, GoogleSite.lease_token == self.lease, *self._mine())
                .with_for_update())
            if row is None:
                db.rollback()
                return
            nudged = row.next_at != self.next_at
            row.need, row.checked_at, row.updated_at = need, moment, moment
            row.checks = 0 if nudged else self.checks + 1
            row.next_at = moment if nudged else moment + delay
            row.lease_token = row.lease_until = None
            db.commit()

    def release(self) -> None:
        with self.factory() as db:
            db.execute(update(GoogleSite).where(
                GoogleSite.site_id == self.site_id, GoogleSite.lease_token == self.lease)
                .values(lease_token=None, lease_until=None, next_at=func.now() + _seconds(DELAYS[2])))
            db.commit()


# ---------- обход (поток site_setup) ----------

def sweep_once(runner=None, deps=None) -> int:
    if not go.add_enabled():
        return 0
    with (deps or _deps).factory()() as db:
        clients = db.scalars(select(GoogleSite.client_id).where(
            GoogleSite.status == "active", GoogleSite.next_at <= func.now(),
            or_(GoogleSite.lease_until.is_(None), GoogleSite.lease_until < func.now()))
            .order_by(GoogleSite.next_at).limit(BATCH)).all()
        db.rollback()
    for client_id in clients:
        submit(client_id, runner, deps)
    return len(clients)


# ---------- кабинет ----------

def progress(db: Session, conn, site) -> tuple[bool, bool]:
    """Для «Запросить доступы у клиента»: подтвердил ли сотрудник, чей это аккаунт Google, и ведет ли сайт карточка
    «Сайт в Google» (тогда шаг называет она одна)."""
    if conn is None or site is None:
        return False, False
    host = host_of(site.url)
    row = _current(db, conn.client_id, conn, host)
    if row is None:
        return False, False
    return row.account_checked, (go.add_enabled() and row.status == "active" and site.gsc_site_url is None
                                 and _allowed(conn, host))


def view(db: Session, client_id) -> dict:
    """Карточка в шаге Google. Только база. status: off (не идет), active, done, expired. need: чего ждем."""
    site = db.scalar(select(Site).where(Site.client_id == client_id))
    conn = connections.get(db, client_id, provider=connections.GOOGLE)
    out = {"offered": go.add_enabled(), "status": "off", "need": None, "busy": False, "can_start": False, "tag": None,
           "site": None, "channel": None, "by_link": bool(conn is not None and conn.delegated_domain),
           "version": shown_version.of(conn), "checked_at": None}
    if site is None or not out["offered"]:
        return out
    host = host_of(site.url)
    row = _current(db, client_id, conn, host)
    active = conn is not None and conn.status == "active"
    if site.gsc_site_url is not None:
        out["status"] = "done" if row is not None and row.status == "done" else "off"
        return out
    if not active:
        return out
    if not _allowed(conn, host):
        return {**out, "need": "grant"}
    if row is None or row.status != "active":  # done без выбранного сайта: выбор сняли, начать можно заново
        return {**out, "status": "expired" if row is not None and row.status == "expired" else "off",
                "can_start": True}
    return {**out, "status": "active", "need": row.need, "site": row.property_url,
            "busy": row.lease_until is not None and row.lease_until > now(),
            "tag": tag_html(row.tag) if row.tag and row.need in MANUAL else None,
            "channel": site_setup.channel_of(db, client_id, site, site_check.last(db, client_id)),
            "checked_at": row.checked_at.isoformat() if row.checked_at else None}
