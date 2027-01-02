"""Доступ клиента к git-репозиторию сайта (канал «репозиторий сайта», решение 131, docs/SITE-REPO.md, раздел 2).

Правила решения 76 перенесены без ослаблений:
- принимается только fine-grained token GitHub (`github_pat_...`) и репозиторий `owner/name` (или ссылка на github.com);
- сохраняется только доступ, проверка которого чтением прошла (репозиторий виден и не архивный, каталог статей и PR
  читаются), иначе в базе ничего не меняется; сохраняет только владелец клиента с согласием (или сам клиент по ссылке
  владельца, `access_github`, docs/GITHUB-APP.md, раздел 3а);
- токен шифруется TOKEN_ENC_KEY (crypto.py), в AAD клиент, провайдер и репозиторий: шифртекст не читается
  в чужой строке,
  подмена репозитория в базе не отправит токен в другой репозиторий; перешифровка `rewrap_all`, проверка копии
  `backup_check` (вид `repo_token`);
- смена хоста сайта в кабинете стирает доступ (`on_site_changed`, reason site_changed);
- отключение стирает токен, маску и репозиторий у нас и затем отзывает токен в GitHub (best effort);
- обращения к GitHub из кабинета не чаще раза в CHECK_INTERVAL секунд на клиента и не больше MAX_PARALLEL на процесс;
- токен не попадает в журналы, ответы API, журнал действий и исключения.

Второй способ доступа (этап 5, Issue #757, docs/GITHUB-APP.md): установка GitHub App Echo AI (`method = 'app'`). Секрета
на клиента нет: в строке номера установки и репозитория, ключ установки выпускает сервер на один репозиторий и на время
вызова (`token_for`). Правила решения 76 те же: сохраняется только проверенный доступ, с согласием владельца клиента,
смена сайта и отключение стирают привязку (удалить приложение в GitHub клиент может сам, ссылка в кабинете).
"""
import hashlib
import json
import re
import threading
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import func, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from echo_api import attempts, client_rows, crypto, gh_guard, shown_version
from echo_api import auth_service as svc
from echo_api import github_app as app_gh
from echo_api.models import AppUser, AuditLog, Client, RepoAccess, Site, now
from echo_api.publishing import github_repo as gh
from echo_api.publishing import repo_link
from echo_api.publishing.repo_detect import DetectError
from echo_api.publishing.repo_format import FormatError, RepoFormat

PROVIDER = "github"
METHOD_TOKEN, METHOD_APP = "token", "app"
# версия текста согласия из кабинета (web/src/repoAccess.ts, CONSENT_RISKS, CONSENT_LABEL): меняется
# вместе с текстом; сохранение с другой версией отклоняется (кабинет открыт со старым текстом), версия пишется в журнал
CONSENT_VERSION = "2026-12-25.1"
# версия отдельного текста согласия на автослияние (блок auto-merge-text в web/src/repoAccess.ts, Issue #755):
# согласие с другой версией не действует (публикатор не сливает, пока клиент не подтвердит новый текст), кроме
# EARLIER_AUTO_MERGE
AUTO_MERGE_VERSION = "2026-12-24.1"
# версия текста согласия для подключения через GitHub App (блок app-consent-text в web/src/repoAccess.ts, Issue #757)
APP_CONSENT_VERSION = "2026-12-25.2"
# версия того же согласия на странице клиента по ссылке (access_github.CONSENT_RISKS): другие пункты о чтении файлов и
# о выключении слияния, остальные дословно те же (сверяет test_access_github)
LINK_CONSENT_VERSION = "2026-12-25.link1"
# версия текста согласия на автослияние для доступа через приложение (блок app-auto-merge-text в web/src/repoAccess.ts)
APP_AUTO_MERGE_VERSION = "2026-12-24.2"
# с этими текстами по ссылке подключенный доступ действует
LINK_CONSENTS = frozenset({LINK_CONSENT_VERSION, "2026-12-23.link1", "2026-12-24.link1"})
# прежние тексты, которые для уже подключенных остаются в силе: новый текст добавил к ним только автослияние, а его у
# подключенных включает сам клиент (выбор Кати 23.12.2026). Подключиться с прежним текстом нельзя
# (с 24.12.2026 текст еще говорит о защите ветки, которую GitHub не применяет, Issue #1591; с 25.12.2026 о правке
# вышедших страниц, решение 1638)
EARLIER_CONSENTS = {"token": frozenset({"2026-12-16.5", "2026-12-23.1", "2026-12-24.1"}),
                    "app": frozenset({"2026-12-17.1", "2026-12-23.2", "2026-12-24.2"})}
# прежние согласия на автослияние действуют, но по своему обещанию: при настроенной защите ветки не сливаем вовсе, даже
# если GitHub ее не применяет (merge_unenforced)
EARLIER_AUTO_MERGE = {"token": frozenset({"2026-12-16.2"}), "app": frozenset({"2026-12-18.1"})}
CHECK_INTERVAL = 10
MAX_PARALLEL = 4
_SLOTS = threading.BoundedSemaphore(MAX_PARALLEL)
# проблемы, после которых доступ не годится до действия клиента (статус needs_action)
PERMANENT = frozenset({"token_invalid", "repo_not_found", "archived", "contents_unreadable", "pulls_unreadable",
                       "forbidden", "repo_moved", *gh_guard.REASONS}) | app_gh.PERMANENT
URL_REPO = re.compile(r"^/([A-Za-z0-9][A-Za-z0-9-]{0,38})/([A-Za-z0-9._-]{1,100}?)(?:\.git)?/?$")


class InputError(ValueError):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


class Busy(Exception):
    """Слоты проверок заняты: 503 busy, к GitHub не обращались."""


def normalize_repo(raw: str) -> str:
    """`owner/name` или ссылка `https://github.com/owner/name` (без userinfo, порта, запроса).
    Иное: InputError("repo")."""
    value = (raw or "").strip()
    if value.lower().startswith(("https://", "http://")):
        parts = urlsplit(value)
        if parts.scheme != "https" or (parts.hostname or "").lower() not in ("github.com", "www.github.com") \
                or parts.username or parts.password or parts.port or parts.query or parts.fragment:
            raise InputError("repo")
        m = URL_REPO.match(parts.path)
        if not m:
            raise InputError("repo")
        value = "%s/%s" % (m.group(1), m.group(2))
    if not gh.valid_repo(value):
        raise InputError("repo")
    return value


def normalize_token(raw: str) -> str:
    value = (raw or "").strip()
    if not gh.TOKEN_RE.match(value):
        raise InputError("not_fine_grained")
    return value


def _aad_field(repo: str) -> str:
    return "token|%s" % repo.lower()


def _encrypt(client_id, repo: str, token: str) -> bytes:
    return crypto.encrypt(token, client_id, PROVIDER, _aad_field(repo))


def _decrypt(row: RepoAccess) -> str:
    return crypto.decrypt(row.token_enc, row.client_id, PROVIDER, _aad_field(row.repo))


def expected_consent(row: RepoAccess | None) -> str:
    """Версия текста согласия для способа доступа строки: у приложения свой текст (другие права и риски)."""
    return APP_CONSENT_VERSION if row is not None and row.method == METHOD_APP else CONSENT_VERSION


def consent_valid(row: RepoAccess, consented: str | None) -> bool:
    """Согласие нынешнего доступа (consent_version) действует: текст нынешний или прежний, который остается в силе."""
    if row.method == METHOD_APP and consented in LINK_CONSENTS:
        return True
    return consented == expected_consent(row) or consented in EARLIER_CONSENTS[row.method]


def token_for(row: RepoAccess, write: bool, gateway: app_gh.Gateway | None = None, fresh: bool = False) -> str:
    """Ключ для обращений к GitHub по строке доступа. token: расшифрованный ключ клиента (CryptoError, KeyUnavailable
    наружу). app: ключ установки на один репозиторий, запись только при write (AppError наружу: permanent значит
    действие клиента, иначе временный сбой). Ключ не сохраняется и не печатается."""
    if row.method == METHOD_APP:
        if row.installation_id is None or row.repository_id is None:
            raise app_gh.AppError("unexpected")
        return (gateway or app_gh.get_gateway()).installation_token(int(row.installation_id), int(row.repository_id),
                                                                    write, fresh=fresh)
    return _decrypt(row)


def get(db: Session, client_id, lock: bool = False) -> RepoAccess | None:
    if not lock:
        return client_rows.one(db, RepoAccess, client_id)
    return db.scalar(select(RepoAccess).where(RepoAccess.client_id == client_id).with_for_update()
                     .execution_options(populate_existing=True))


def site_of(db: Session, client_id) -> Site | None:
    return client_rows.one(db, Site, client_id)


def _host(url: str) -> str:
    parts = urlsplit(url or "")
    return (parts.hostname or "").lower() if parts.scheme == "https" else ""


def _audit(db: Session, client_id, user_id, action: str, role: str = "client", **detail) -> None:
    """Журнал клиента: без токена и маски."""
    db.add(AuditLog(client_id=client_id, actor_user_id=user_id, actor_role=role, action=action, detail=detail))


def _nudge_setup(db: Session, client_id) -> None:
    from echo_api import site_setup  # site_setup -> repo_access: импорт на месте, без цикла

    site_setup.nudge(db, client_id)  # настройка сайта могла ждать доступа к репозиторию (Issue #1207)


def consent_version(db: Session, client_id) -> str | None:
    """Версия текста согласия, с которым сохранен нынешний доступ: из последней записи журнала `repo.connect` или
    `repo.consent` (повторное подтверждение без нового ключа; отдельного поля в таблице нет, решение 736). None:
    записи нет или в ней нет версии (тогда считать устаревшей)."""
    detail = db.scalar(select(AuditLog.detail)
                       .where(AuditLog.client_id == client_id, AuditLog.action.in_(("repo.connect", "repo.consent")))
                       .order_by(AuditLog.id.desc()).limit(1))
    value = detail.get("consent_version") if isinstance(detail, dict) else None
    return value if isinstance(value, str) else None


def begin_attempt(db: Session, client_id, after: int | None = None) -> int:
    """Номер попытки без учета частоты обращений (`attempts`). after: номер начала, которое эта попытка продолжает
    (выбор репозитория после возврата с GitHub); доступ с тех пор меняли: 0."""
    attempts.ensure(db, RepoAccess, client_id, get(db, client_id))
    return attempts.start(db, RepoAccess, client_id, *([] if after is None else [RepoAccess.changed_seq <= after]))


def allow_call(db: Session, client_id) -> int:
    """Одно обращение к GitHub из кабинета в CHECK_INTERVAL секунд на клиента: номер попытки (`attempts`) или 0, если
    рано. Строки нет: создается пустая (revoked)."""
    attempts.ensure(db, RepoAccess, client_id, get(db, client_id))
    return attempts.start(
        db, RepoAccess, client_id,
        (RepoAccess.last_check_at.is_(None))
        | (RepoAccess.last_check_at < func.now() - text("interval '%d seconds'" % CHECK_INTERVAL)),
        last_check_at=func.now())


def site_host(db: Session, client_id) -> str:
    site = site_of(db, client_id)
    return _host(site.url) if site is not None else ""


def outdated(db: Session, client_id, attempt: int, host: str) -> str | None:
    """Почему начатое подключение уже не к месту: site_changed (адрес сайта другой), superseded (доступ с тех пор
    сохранили, отключили или меняли адрес). None: можно продолжать."""
    if site_host(db, client_id) != host:
        return "site_changed"
    row = get(db, client_id)
    return "superseded" if row is not None and attempt < row.changed_seq else None


class Checker:
    """Проверка чтением. Тесты подменяют transport (поддельный GitHub) и app (поддельное приложение)."""

    def __init__(self, transport=None, app: app_gh.Gateway | None = None):
        self._transport = transport
        self._app = app

    @property
    def app(self) -> app_gh.Gateway:
        return self._app or app_gh.get_gateway()

    def check(self, token: str, repo: str, directory: str | None) -> gh.AccessReport:
        if not _SLOTS.acquire(blocking=False):
            raise Busy()
        try:
            client = gh.GitHubClient(token, repo, transport=self._transport, budget=25.0)
            try:
                return gh.check_access(client, directory or "")
            finally:
                client.close()
        finally:
            _SLOTS.release()

    def names_site(self, token: str, repo: str, host: str) -> bool:
        """Репозиторий сам называет этот адрес сайта (`repo_link`). Busy, DetectError."""
        if not _SLOTS.acquire(blocking=False):
            raise Busy()
        try:
            client = gh.GitHubClient(token, repo, transport=self._transport, budget=25.0)
            try:
                return repo_link.names_site(client, host)
            finally:
                client.close()
        finally:
            _SLOTS.release()

    def revoke(self, token: str) -> bool:
        return gh.revoke_token(token, transport=self._transport)


def get_checker() -> Checker:
    return Checker()


class ConnectError(Exception):
    def __init__(self, code: str, status: int = 422):
        super().__init__(code)
        self.code, self.status = code, status


def _directory(row: RepoAccess | None, repo: str) -> str | None:
    if row is None or row.repo is None or row.repo.lower() != repo.lower() or not isinstance(row.format, dict):
        return None
    d = row.format.get("dir")
    return d if isinstance(d, str) else None


def _still_owner(db: Session, client_id, user_id) -> None:
    """Проект передали другому сотруднику, пока запрос ждал GitHub или блокировку: прежний владелец не сохраняет и
    не отключает доступ. Клиент взят раньше сайта и без человека: иначе журнал ждал бы его, держа сайт, навстречу
    сохранению сайта (Issue #1514)."""
    if user_id is not None and not svc.lock_owner(db, user_id, client_id):
        db.rollback()
        raise ConnectError("owner_only", 403)
    if user_id is None:
        db.execute(select(Client.id).where(Client.id == client_id).with_for_update(read=True, key_share=True))


def _lock_current(db: Session, client_id, attempt: int, host: str) -> RepoAccess:
    """Строка доступа под блокировкой (сайт, затем доступ), если попытка еще последняя и сайт тот же, для которого ее
    начали. Иначе ConnectError 409: site_changed, superseded."""
    site = db.scalar(select(Site).where(Site.client_id == client_id).with_for_update()
                     .execution_options(populate_existing=True))
    if site is None or _host(site.url) != host:
        db.rollback()
        raise ConnectError("site_changed", 409)
    row = get(db, client_id, lock=True)
    if row is None:
        row = RepoAccess(client_id=client_id, status="revoked")
        db.add(row)
    elif attempt < row.changed_seq:
        db.rollback()
        raise ConnectError("superseded", 409)
    return row


def _merge_on_connect(row: RepoAccess, method: str, same_repo: bool, agreed: bool) -> bool:
    """Автослияние при сохранении доступа, до смены способа в строке. Согласие на подключение содержит и его: новое
    подключение включает, час до слияния идет от каждого нового согласия. Пока доступ подключен, выключенное не
    включается ничем: ни новым ключом, ни сменой способа, ни другим именем репозитория (его могли переименовать).
    agreed False: вызов из кода без текста, ничего не включает. True: дано новое согласие."""
    if row.status != "revoked" and row.auto_merge_at is None:
        return False
    if agreed:
        row.auto_merge_at = now()
        row.auto_merge_version = APP_AUTO_MERGE_VERSION if method == METHOD_APP else AUTO_MERGE_VERSION
    elif not same_repo or row.method != method:
        row.auto_merge_at, row.auto_merge_version = None, None  # согласие давалось к другому репозиторию или тексту
    return agreed


def _learn_engine(db: Session, client_id) -> dict:
    """Репозиторий сам назвал адрес сайта: неизвестный движок записываем «сайт из репозитория», иначе публикатор ждет
    ответа, который мы уже знаем (как `wp_credentials.learn_engine`). Названный человеком не трогаем. Строка сайта
    заблокирована вызывающим. Возвращает добавку к записи журнала."""
    done = db.scalar(update(Site).where(Site.client_id == client_id, Site.engine == "unknown")
                     .values(engine="static", updated_at=now()).returning(Site.id))
    return {"by_link": True, **({"engine_set": True} if done is not None else {})}


def connect(db: Session, checker: Checker, client_id, user_id, repo_raw: str, token_raw: str, *, consent: bool,
            limit: bool = True, consent_version: str | None = None) -> RepoAccess:
    """Проверить доступ чтением и сохранить зашифрованным. Непроверенный доступ не сохраняется. ConnectError при отказе.
    Формат статьи сохраняется, только если репозиторий тот же (иначе его заново подтверждает админ)."""
    if not consent:
        raise ConnectError("consent_required")
    if consent_version is not None and consent_version != CONSENT_VERSION:
        raise ConnectError("consent_outdated", 409)  # клиент согласился с другим текстом: кабинет перезагрузить
    try:
        repo, token = normalize_repo(repo_raw), normalize_token(token_raw)
    except InputError as e:
        raise ConnectError(e.code) from None
    host = site_host(db, client_id)
    if not host:
        raise ConnectError("no_site")
    attempt = allow_call(db, client_id) if limit else begin_attempt(db, client_id)
    if not attempt:
        raise ConnectError("rate_limited", 429)
    directory = _directory(get(db, client_id), repo)
    try:
        report = checker.check(token, repo, directory)
    except Busy:
        raise ConnectError("busy", 503) from None
    if report.problem is not None:
        raise ConnectError(report.problem)
    _still_owner(db, client_id, user_id)
    row = _lock_current(db, client_id, attempt, host)
    replaced = row.status != "revoked"
    same_repo = row.repo is not None and row.repo.lower() == repo.lower()
    merge_agreed = _merge_on_connect(row, METHOD_TOKEN, same_repo, consent_version is not None)
    row.method, row.installation_id, row.repository_id = METHOD_TOKEN, None, None
    row.repo = repo
    row.base_branch = report.base_branch
    row.token_enc = _encrypt(client_id, repo, token)
    row.token_last4 = token[-4:]
    row.token_expires_at = report.expires_at
    if not same_repo:
        row.format, row.format_confirmed_at, row.format_source = None, None, None
        row.format_proposal, row.format_proposed_at = None, None  # предложение относилось к прежнему репозиторию
    row.status, row.reason = "active", None
    row.created_by = user_id
    row.consented_at = row.created_at = row.updated_at = row.checked_at = now()
    row.revoked_at = None
    attempts.saved(row, attempt)
    _audit(db, client_id, user_id, "repo.connect", method=METHOD_TOKEN, replaced=replaced, same_repo=same_repo,
           consent_version=consent_version,  # без версии (вызов из кода) запись не считается согласием с текстом
           expires=row.token_expires_at.isoformat() if row.token_expires_at else None)
    if merge_agreed:
        _audit(db, client_id, user_id, "repo.auto_merge", enabled=True, version=row.auto_merge_version, by="connect")
    _nudge_setup(db, client_id)
    if not same_repo:
        _page_edits_lost(db, client_id, user_id, "repo_changed")
    db.commit()
    return row


def connect_app(db: Session, checker: Checker, client_id, user_id, cand: app_gh.Candidate, *,
                consent_version: str | None, attempt: int | None = None, host: str | None = None,
                link_valid=None) -> RepoAccess:
    """Сохранить доступ через установку GitHub App (этап 5). cand: установка и репозиторий, которые этот человек видит
    и куда может писать (проверено ключом пользователя при возврате с GitHub, github_app.Gateway.candidates). Доступ
    проверяется чтением ключом установки (только чтение, один репозиторий); непроверенный не сохраняется.
    attempt и host: номер попытки и сайт, для которого подключение начали (None: начинается здесь).
    link_valid(db): доступ дают по ссылке клиента (`access_github`): ссылка еще действует. Тогда репозиторий обязан сам
    называть адрес сайта (`repo_link`, иначе not_this_site), а работающий доступ не заменяется (already_connected).
    ConnectError как у connect, плюс коды приложения (app_removed, app_repo_removed, app_suspended, network)."""
    if consent_version != (APP_CONSENT_VERSION if link_valid is None else LINK_CONSENT_VERSION):
        raise ConnectError("consent_outdated", 409)
    repo = cand.repo
    if not gh.valid_repo(repo):
        raise ConnectError("repo")
    host = host or site_host(db, client_id)
    if not host:
        raise ConnectError("no_site")
    if attempt is None:
        attempt = begin_attempt(db, client_id)
    directory = _directory(get(db, client_id), repo)
    db.rollback()
    try:
        # свежий ключ: прежний из памяти мог получить отказ GitHub (клиент переподключает именно после отказа)
        token = checker.app.installation_token(cand.installation_id, cand.repository_id, write=False, fresh=True)
    except app_gh.AppError as e:
        raise ConnectError(e.code, 422 if e.permanent else 503) from None
    try:
        report = checker.check(token, repo, directory)
        ours = report.problem is not None or link_valid is None or checker.names_site(token, repo, host)
    except Busy:
        raise ConnectError("busy", 503) from None
    except DetectError as e:
        raise ConnectError(e.code if e.code in PERMANENT else "network", 503) from None
    if report.problem is not None:
        raise ConnectError(report.problem)
    if not ours:
        raise ConnectError("not_this_site")
    _still_owner(db, client_id, user_id)
    if link_valid is not None and not link_valid(db):
        db.rollback()
        raise ConnectError("invalid_link", 410)
    row = _lock_current(db, client_id, attempt, host)
    if link_valid is not None and row.status == "active":
        db.rollback()
        raise ConnectError("already_connected", 409)
    taken = db.scalar(select(RepoAccess.id).where(RepoAccess.repository_id == cand.repository_id,
                                                  RepoAccess.client_id != client_id, RepoAccess.status != "revoked"))
    if taken is not None:
        # один репозиторий у одного клиента Echo AI: иначе статьи и автослияние другого клиента шли бы от нашего
        # приложения по установке, которую владелец репозитория ставил для своего клиента (уникальный индекс 0076)
        db.rollback()
        raise ConnectError("repo_taken", 409)
    replaced = row.status != "revoked"
    same_repo = row.repo is not None and row.repo.lower() == repo.lower()
    merge_agreed = _merge_on_connect(row, METHOD_APP, same_repo, True)
    previous = row.installation_id
    row.method, row.installation_id, row.repository_id = METHOD_APP, cand.installation_id, cand.repository_id
    row.repo = repo
    row.base_branch = report.base_branch
    row.token_enc, row.token_last4, row.token_expires_at = None, None, None
    if not same_repo:
        row.format, row.format_confirmed_at, row.format_source = None, None, None
        row.format_proposal, row.format_proposed_at = None, None  # предложение относилось к прежнему репозиторию
    row.status, row.reason = "active", None
    row.created_by = user_id
    row.consented_at = row.created_at = row.updated_at = row.checked_at = now()
    row.revoked_at = None
    attempts.saved(row, attempt)
    try:
        db.flush()
    except IntegrityError:  # другой клиент подключил тот же репозиторий в ту же секунду (uq_repo_access_repository)
        db.rollback()
        raise ConnectError("repo_taken", 409) from None
    actor = user_id if link_valid is None else None  # по ссылке разрешает клиент: автором в журнале сотрудника не пишем
    _audit(db, client_id, actor, "repo.connect", method=METHOD_APP, replaced=replaced, same_repo=same_repo,
           installation_id=cand.installation_id, repository_id=cand.repository_id, account=cand.account,
           consent_version=consent_version, **(_learn_engine(db, client_id) if link_valid is not None else {}))
    if merge_agreed:
        _audit(db, client_id, actor, "repo.auto_merge", enabled=True, version=row.auto_merge_version,
               by="connect" if link_valid is None else "link")
    _nudge_setup(db, client_id)
    if not same_repo:
        _page_edits_lost(db, client_id, user_id, "repo_changed")
    db.commit()
    if previous is not None and previous != cand.installation_id:
        checker.app.forget(int(previous))
    return row


def recheck(db: Session, checker: Checker, client_id, user_id,
            role: str = "client") -> tuple[RepoAccess, str | None]:
    """Повторная проверка сохраненного доступа чтением (кнопка «Проверить»). Возвращает (строка, временный сбой):
    сбой сети или GitHub (`network`, `unexpected`) статус не меняет и возвращается отдельно, чтобы кабинет не молчал.
    Негодный доступ (токен отозван, репозиторий перенесен или закрыт) переводит строку в needs_action с причиной,
    годный возвращает active. Итог пишется условным UPDATE только если в строке все тот же токен: за время проверки
    клиент мог заменить или отключить доступ. Итог проверки, начатой позже, более ранняя не затирает: возвращается
    то, что записано, без временного сбоя. ConnectError: not_connected 409, rate_limited 429, reconnect_needed 409
    (токен не читается), busy 503; KeyUnavailable идет наружу. role: system у суточной проверки (repo_health)."""
    row = get(db, client_id)
    if row is None or row.status == "revoked":
        raise ConnectError("not_connected", 409)
    attempt = allow_call(db, client_id)
    if not attempt:
        raise ConnectError("rate_limited", 429)
    row = get(db, client_id, lock=True)
    if row is None or row.status == "revoked":
        db.rollback()
        raise ConnectError("not_connected", 409)
    used, repo, directory = row.token_enc, row.repo, _directory(row, row.repo)
    method, installation = row.method, row.installation_id
    prior = (row.status, row.reason)
    try:
        # у приложения свежий ключ с правом записи: GitHub выдает его, только если установка дает запись в этот
        # репозиторий, поэтому успешная проверка снимает и причину forbidden (чтение ключом клиента этого не доказывает)
        token = token_for(row, write=method == METHOD_APP, gateway=checker.app, fresh=True)
    except crypto.KeyUnavailable:
        db.rollback()
        raise
    except crypto.CryptoError:
        db.rollback()
        raise ConnectError("reconnect_needed", 409) from None
    except app_gh.AppError as e:
        db.rollback()
        token, report = None, gh.AccessReport(e.code if e.permanent else "network")
    else:
        db.rollback()  # блокировку строки не держим на время обращения к GitHub
    if token is not None:
        try:
            report = checker.check(token, repo, directory)
        except Busy:
            raise ConnectError("busy", 503) from None
    values: dict[str, Any] = {"checked_at": now()}
    transient = None
    if report.problem is None and prior == ("needs_action", "forbidden") and method != METHOD_APP:
        # публикатор получил отказ на запись, а проверка читает ключом клиента: «читается» не доказывает, что запись
        # разрешена, поэтому прежняя причина остается, пока клиент не сохранит токен заново (с правами на запись)
        values["checked_seq"] = attempt
    elif report.problem is None:
        values.update(status="active", reason=None, token_expires_at=report.expires_at, base_branch=report.base_branch,
                      updated_at=now(), checked_seq=attempt)
    elif report.problem in PERMANENT:
        values.update(status="needs_action", reason=report.problem, updated_at=now(), checked_seq=attempt)
    else:
        transient = report.problem
    same = (RepoAccess.token_enc == used) if method == METHOD_TOKEN else \
        ((RepoAccess.method == METHOD_APP) & (RepoAccess.installation_id == installation)
         & (func.lower(RepoAccess.repo) == (repo or "").lower()))
    hold_place(db, client_id, user_id)  # журнал ниже ссылается на человека и клиента
    done = db.execute(update(RepoAccess).where(RepoAccess.id == row.id, RepoAccess.status != "revoked", same,
                                               RepoAccess.checked_seq <= attempt).values(**values)).rowcount == 1
    _audit(db, client_id, user_id, "repo.check", role=role, problem=report.problem, **({} if done else {"stale": True}))
    db.commit()
    db.refresh(row)
    return row, transient if done else None


def set_format(db: Session, client_id, raw, admin_user_id, expected_repo: str | None = None,
               html_checked: bool = False) -> RepoAccess:
    """Формат статьи (админ Echo AI). FormatError при неверной настройке или ConnectError, если доступа нет.
    expected_repo: репозиторий, по которому админ составил формат (предложение, этап 4а); клиент мог сменить его
    между предложением и подтверждением: тогда 409 repo_changed, формат чужого репозитория не сохраняется.
    html_checked: админ проверил пробным файлом, что сайт показывает тело HTML оформленным; без отметки новый формат с
    телом html не принимается (html_unchecked), уже подтвержденный с html правится как прежде (решение 2109)."""
    site = site_of(db, client_id)
    hold_place(db, client_id, admin_user_id)
    row = get(db, client_id, lock=True)
    if row is None or row.status == "revoked":
        db.rollback()
        raise ConnectError("no_access", 409)
    if expected_repo is not None and (row.repo or "").lower() != expected_repo.lower():
        db.rollback()
        raise ConnectError("repo_changed", 409)
    fmt = RepoFormat.parse(raw, site.url if site else "")
    if fmt.body == "html" and not html_checked and not (row.format_confirmed_at and _html_body(row.format)):
        raise FormatError("html_unchecked")
    row.format = fmt.to_json()
    row.format_confirmed_at = row.updated_at = now()
    row.format_source = "admin"
    row.format_proposal, row.format_proposed_at = None, None  # формат решен: прежнее предложение больше не нужно
    _audit(db, client_id, admin_user_id, "repo.format", role="admin", dir=fmt.dir, file=fmt.file,
           html_checked=html_checked and fmt.body == "html")
    db.commit()
    return row


# Предложение формата (решение 895 (4), docs/SITE-REPO-ISOLATION.md, раздел 6). Владелец клиента подтверждает сам
# только предложение высокой уверенности: источник договор или распознавание, формат есть, адрес подтвержден живой
# страницей существующей статьи, сайт собирается по push в ветку по умолчанию, и нет других предупреждений.
# product_code (код продукта рядом с сайтом) подтверждению не мешает: решает клиент, экран честно предупреждает.
CLIENT_CONFIRMABLE = frozenset({"product_code"})
PROPOSAL_TTL = 7 * 24 * 3600  # старше: сайт мог измениться, предложение составляется заново


def proposal_confidence(body: dict) -> tuple[str, list[str]]:
    """("high" | "team", причины для команды): коды предупреждений, кроме тех, что клиент может принять сам."""
    ev = body.get("evidence") or {}
    reasons = [w for w in body.get("warnings") or [] if w not in CLIENT_CONFIRMABLE]
    if body.get("format") is None and "no_format" not in reasons:
        reasons.append("no_format")
    if ev.get("source") not in ("contract", "detect"):
        reasons.append("source_unknown")
    if ev.get("url_confirmed") is not True and "url_unconfirmed" not in reasons:
        reasons.append("url_unconfirmed")
    if not ev.get("deploy_workflows") and "no_deploy_workflow" not in reasons:
        reasons.append("no_deploy_workflow")
    return ("team" if reasons else "high"), reasons[:20]


def proposal_hash(proposal: dict | None) -> str | None:
    """Отпечаток предложения: клиент подтверждает именно то, что видел (а не составленное после)."""
    if not isinstance(proposal, dict):
        return None
    raw = json.dumps({"format": proposal.get("format"), "repo": proposal.get("repo")}, sort_keys=True,
                     ensure_ascii=False)
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


def format_wait(row: RepoAccess | None) -> str | None:
    """Чего ждет доступ в состоянии no_format (`state`; кабинет говорит это первым): study, предложения нет или готовое
    устарело, кабинет изучит репозиторий; confirm, предложение готово, подтверждает владелец кабинета; article, все
    решено, кроме адреса, а проверить его не на чем: в репозитории нет ни одной статьи; team, решает команда.
    None: доступа нет."""
    if row is None or row.status == "revoked":
        return None
    if row.format_confirmed_at is not None:
        return "team"  # формат подтвержден, но к нынешнему сайту не подходит: клиент его не меняет
    prop = row.format_proposal
    if not isinstance(prop, dict):
        return "study"
    if prop.get("confidence") == "high":
        return "study" if _proposal_stale(row) else "confirm"
    # статьи есть, но страница не открылась или лежат они не там, где сказано в договоре: новая статья не поможет
    empty = (prop.get("evidence") or {}).get("no_articles") is True
    reasons = set(prop.get("reasons") or [])
    only_url = "url_unconfirmed" in reasons and reasons <= {"url_unconfirmed", "contract_dir_missing"}
    return "article" if empty and only_url else "team"


def _html_body(fmt) -> bool:
    return isinstance(fmt, dict) and fmt.get("body", "html") == "html"


def _proposal_stale(row: RepoAccess) -> bool:
    """Предложению больше недели или оно составлено до решения 2109 с телом html: кабинет изучит репозиторий снова."""
    prop = row.format_proposal
    if isinstance(prop, dict) and prop.get("confidence") == "high" and _html_body(prop.get("format")):
        return True
    return row.format_proposed_at is None or (now() - row.format_proposed_at).total_seconds() >= PROPOSAL_TTL


def store_proposal(db: Session, client_id, user_id, body: dict, role: str) -> RepoAccess | None:
    """Сохранить предложение, если доступ тот же (репозиторий не сменили, пока читали). Подтвержденный формат не
    трогается. None: доступа нет или репозиторий другой (предложение отброшено)."""
    hold_place(db, client_id, user_id)
    row = get(db, client_id, lock=True)
    if row is None or row.status == "revoked" or (row.repo or "").lower() != (body.get("repo") or "").lower():
        db.rollback()
        return None
    level, reasons = proposal_confidence(body)
    ev = body.get("evidence") or {}
    row.format_proposal = {"repo": row.repo, "format": body.get("format"),
                           "warnings": list(body.get("warnings") or [])[:30], "evidence": ev,
                           "source": ev.get("source"), "confidence": level, "reasons": reasons}
    row.format_proposed_at = row.updated_at = now()
    _audit(db, client_id, user_id, "repo.format_propose", role=role, source=ev.get("source"), confidence=level,
           ok=body.get("format") is not None)
    db.commit()
    return row


def confirm_proposal(db: Session, client_id, user_id, seen: str) -> RepoAccess:
    """Владелец клиента подтверждает предложение высокой уверенности. ConnectError: no_access 409, format_confirmed 409
    (формат уже подтвержден: менять его через команду), needs_action 409 (доступ сломан: сначала клиент чинит доступ,
    как у изучения репозитория), no_proposal 409, proposal_changed 409 (отпечаток не тот, что
    видел клиент, или предложение устарело), team_review 409 (предложение проверяет команда). FormatError: формат не
    проходит разбор с нынешним адресом сайта."""
    hold_place(db, client_id, user_id)
    row = get(db, client_id, lock=True)
    if row is None or row.status == "revoked":
        db.rollback()
        raise ConnectError("no_access", 409)
    if row.format_confirmed_at is not None and row.format is not None:
        db.rollback()
        raise ConnectError("format_confirmed", 409)
    if row.status == "needs_action":
        db.rollback()
        raise ConnectError("needs_action", 409)
    prop = row.format_proposal
    if not isinstance(prop, dict) or row.format_proposed_at is None:
        db.rollback()
        raise ConnectError("no_proposal", 409)
    same_repo = (prop.get("repo") or "").lower() == (row.repo or "").lower()
    if _proposal_stale(row) or proposal_hash(prop) != seen or not same_repo:
        db.rollback()
        raise ConnectError("proposal_changed", 409)
    level, _ = proposal_confidence({"format": prop.get("format"), "warnings": prop.get("warnings"),
                                    "evidence": prop.get("evidence")})
    if level != "high" or prop.get("confidence") != "high":
        db.rollback()
        raise ConnectError("team_review", 409)
    site = site_of(db, client_id)
    fmt = RepoFormat.parse(prop.get("format"), site.url if site else "")
    row.format = fmt.to_json()
    row.format_confirmed_at = row.updated_at = now()
    row.format_source = prop.get("source")
    _audit(db, client_id, user_id, "repo.format_confirm", source=row.format_source, dir=fmt.dir, file=fmt.file)
    db.commit()
    return row


def mark_problem(db: Session, client_id, repo: str, reason: str) -> bool:
    """Публикатор получил отказ доступа (токен, права, перенос репозитория): needs_action, если в строке
    тот же репозиторий."""
    if reason not in PERMANENT:
        return False
    _hold_site(db, client_id)
    done = db.execute(update(RepoAccess).where(RepoAccess.client_id == client_id, RepoAccess.status == "active",
                                               func.lower(RepoAccess.repo) == repo.lower())
                      .values(status="needs_action", reason=reason, updated_at=now(),
                              **attempts.refused(RepoAccess))).rowcount
    if done:
        _audit(db, client_id, None, "repo.needs_action", role="system", reason=reason)
    db.commit()
    return bool(done)


def revoke(db: Session, client_id, user_id, reason: str = "client") -> str | None:
    """Стереть доступ у нас. Возвращает токен клиента до стирания (для отзыва в GitHub) или None. Нечитаемый токен
    стирается. У доступа через приложение токена нет (None): установку удаляет клиент в GitHub."""
    return _revoke(db, client_id, user_id, reason)[1]


def _revoke(db: Session, client_id, user_id, reason: str,
            expected: str | None = None) -> tuple[bool, str | None, str | None]:
    """(был ли доступ, токен, способ). «Был ли» решается под блокировкой строки: два отключения подряд дают одно.
    Проект передали другому, пока запрос ждал: ConnectError owner_only. user_id None: удаление данных, человека нет."""
    _still_owner(db, client_id, user_id)
    _hold_site(db, client_id)
    row = get(db, client_id, lock=True)
    shown_version.check(db, row, expected)
    if row is None or row.status == "revoked":
        db.rollback()
        return False, None, None
    method, installation = row.method, row.installation_id
    token = None
    if method == METHOD_TOKEN:
        try:
            token = _decrypt(row)
        except crypto.KeyUnavailable:
            db.rollback()
            raise
        except crypto.CryptoError:
            token = None
    _erase(db, row, reason)
    _audit(db, client_id, user_id, "repo.disconnect", reason=reason, method=method)
    db.commit()
    if installation is not None:
        app_gh.get_gateway().forget(int(installation))
    return True, token, method


def disconnect(db: Session, checker: Checker, client_id, user_id, expected: str | None = None) -> dict:
    """Отключение клиентом: стереть у нас, затем отозвать токен в GitHub (необратимо, GitHub уведомит
    владельца токена). expected: версия с экрана (shown_version); доступ уже другой: Changed, ничего не стерто."""
    had, token, method = _revoke(db, client_id, user_id, "client", expected)
    if not had:
        return {"disconnected": False, "remote_revoked": False}
    if method == METHOD_APP:
        # отзывать нечего: ключи установки живут час и у нас не хранятся; приложение удаляет клиент в GitHub
        return {"disconnected": True, "remote_revoked": False, "method": METHOD_APP, "app_page": app_gh.page_url()}
    remote = False
    if token is not None:  # нечитаемый токен стерт у нас, отзывать в GitHub нечего: клиент удалит его там сам
        try:
            remote = bool(checker.revoke(token))
        except Exception:  # noqa: BLE001 - у нас уже стерто; клиент удалит токен в GitHub сам
            remote = False
    _audit(db, client_id, user_id, "repo.remote_revoke", remote_revoked=remote)
    db.commit()
    return {"disconnected": True, "remote_revoked": remote}


def _hold_site(db: Session, client_id) -> None:
    """Порядок строк: клиент, сайт, доступ, как у put_site, правки страниц (_lock) и connect (клиента он берет в
    lock_owner)."""
    db.execute(select(Client.id).where(Client.id == client_id).with_for_update(read=True, key_share=True))
    db.execute(select(Site.id).where(Site.client_id == client_id).with_for_update(key_share=True))


def hold_place(db: Session, client_id, user_id) -> None:
    """Перед записью ответа «где выходят статьи», блога и доступа к репозиторию: человек, клиент, сайт, как у put_site.
    Иначе журнал ждал бы человека и клиента, уже держа строку сайта или доступа, навстречу сохранению сайта (взаимная
    блокировка, ответ 500, #1206)."""
    db.execute(select(AppUser.id).where(AppUser.id == user_id).with_for_update(read=True, key_share=True))
    _hold_site(db, client_id)


def _page_edits_lost(db: Session, client_id, user_id, reason: str) -> None:
    from echo_api import page_edit, page_merge  # page_edit -> repo_access: импорт на месте, без цикла

    page_edit.on_access_lost(db, client_id, user_id, reason)  # разрешения на правку страниц были к этому репозиторию
    page_merge.on_access_lost(db, client_id, user_id, reason)


def _erase(db: Session, row: RepoAccess, reason: str) -> None:
    from echo_api import dzen_repo  # по месту: он сам читает этот модуль

    dzen_repo.forbid(db, row.client_id, None, lost=True)
    _page_edits_lost(db, row.client_id, None, "site_changed" if reason == "site_changed" else "disconnected")
    db.execute(update(RepoAccess).where(RepoAccess.id == row.id).values(
        status="revoked", reason=reason, repo=None, token_enc=None, token_last4=None, token_expires_at=None,
        installation_id=None, repository_id=None,
        base_branch=None, auto_merge_at=None, auto_merge_version=None, format_proposal=None, format_proposed_at=None,
        reach=None, reach_at=None, revoked_at=now(), updated_at=now(), **attempts.changed(RepoAccess)))


def on_site_changed(db: Session, client_id, new_site_url: str, user_id) -> bool:
    """Хост сайта в кабинете изменился: доступ и формат относятся к прежнему сайту и стираются.
    Вызывается до сохранения нового адреса и без commit, как у WordPress: сайт и стирание в одной транзакции."""
    _hold_site(db, client_id)
    row = get(db, client_id, lock=True)
    if row is None:
        return False
    site = site_of(db, client_id)
    new = _host(new_site_url)
    if row.status == "revoked":
        if site is not None and new != _host(site.url):  # начатое для прежнего адреса не сохраняется
            db.execute(update(RepoAccess).where(RepoAccess.id == row.id).values(**attempts.changed(RepoAccess)))
        return False
    fmt_host = _host(row.format.get("url", "")) if isinstance(row.format, dict) else ""
    if new and site is not None and new == _host(site.url) and (not fmt_host or fmt_host == new):
        return False
    method = row.method
    _erase(db, row, "site_changed")
    db.execute(update(RepoAccess).where(RepoAccess.id == row.id).values(
        format=None, format_confirmed_at=None, format_source=None, format_proposal=None, format_proposed_at=None))
    _audit(db, client_id, user_id, "repo.disconnect", reason="site_changed", method=method)
    return True


@dataclass(frozen=True)
class Loaded:
    token: str
    repo: str
    fmt: RepoFormat
    auto_merge: bool = False  # клиент разрешил сливать свои PR статей (действующая версия текста, Issue #755)
    merge_unenforced: bool = False  # согласие разрешает сливать и при защите ветки, которую GitHub не применяет
    installation_id: int | None = None  # доступ через приложение: при отказе GitHub ключи установки стираются из памяти


def offered_proposal(row: RepoAccess | None, status: str) -> dict | None:
    """Предложение, которое сотрудник может взять в форму формата (Issue #1020, #1802). Дается, пока формата нет.

    Подтвержден, но не подходит к сайту (`no_format`): годится лишь изучение позже подтверждения, иначе это
    то самое предложение, по которому уже подтверждали. status: `state_of`."""
    if row is None or status != "no_format":
        return None
    prop, at = row.format_proposal, row.format_proposed_at
    if not isinstance(prop, dict) or at is None:
        return None
    return prop if row.format_confirmed_at is None or at > row.format_confirmed_at else None


def state(db: Session, client_id) -> str:
    """none (нет доступа), active, needs_action, no_format (доступ есть, формат не подтвержден или не к этому сайту)."""
    return state_of(get(db, client_id), site_of(db, client_id))


def state_of(row: RepoAccess | None, site: Site | None) -> str:
    """`state` по уже прочитанным строкам."""
    if row is None or row.status == "revoked":
        return "none"
    if row.status != "active":
        return "needs_action"
    return "active" if format_fits(row, site) else "no_format"


def format_fits(row: RepoAccess, site: Site | None) -> bool:
    """Формат подтвержден и подходит к нынешнему адресу сайта."""
    if site is None or not row.format_confirmed_at:
        return False
    try:
        RepoFormat.parse(row.format, site.url)
    except FormatError:
        return False
    return True


def target(db: Session, client_id) -> str | None:
    """Назначение строк публикации действующего доступа (`repo_target`), без ключей; None: публиковать некуда."""
    row, site = get(db, client_id), site_of(db, client_id)
    if row is None or not row.repo or site is None or state(db, client_id) != "active":
        return None
    return gh.repo_target(row.repo, RepoFormat.parse(row.format, site.url).dir)


def load(db: Session, client_id) -> Loaded | None:
    """Для публикатора: действующий доступ с подтвержденным форматом, адрес статьи на хосте текущего сайта.
    Иначе None. CryptoError и KeyUnavailable идут наружу (сбой ключа не выдается за «нет доступа»), AppError тоже
    (у приложения ключ установки с правом записи выпускается здесь)."""
    if state(db, client_id) != "active":
        return None
    row = get(db, client_id)
    site = site_of(db, client_id)
    fmt = RepoFormat.parse(row.format, site.url)
    iid = int(row.installation_id) if row.method == METHOD_APP and row.installation_id else None
    return Loaded(token_for(row, write=True), row.repo, fmt, auto_merge=auto_merge_on(row),
                  merge_unenforced=merge_unenforced(row), installation_id=iid)


def reconfirm_consent(db: Session, client_id, user_id, version: str) -> RepoAccess:
    """Клиент подтверждает новый текст согласия для уже сохраненного доступа, без нового ключа (приемка PR 779, Н3).
    ConnectError: not_connected 409, consent_outdated 409 (кабинет открыт со старым текстом)."""
    hold_place(db, client_id, user_id)
    row = get(db, client_id, lock=True)
    if row is None or row.status == "revoked":
        db.rollback()
        raise ConnectError("not_connected", 409)
    expected = expected_consent(row)
    if version != expected:
        db.rollback()
        raise ConnectError("consent_outdated", 409)
    row.consented_at = row.updated_at = now()
    _audit(db, client_id, user_id, "repo.consent", consent_version=expected, method=row.method)
    db.commit()
    return row


def expected_auto_merge(row: RepoAccess | None) -> str:
    """Версия текста согласия на автослияние для способа доступа: у приложения сливает приложение, а не ваш ключ."""
    return APP_AUTO_MERGE_VERSION if row is not None and row.method == METHOD_APP else AUTO_MERGE_VERSION


def auto_merge_on(row: RepoAccess | None) -> bool:
    """Автослияние действует: доступ не отключен и согласие дано с нынешним текстом своего способа или с прежним,
    который остается в силе."""
    return (row is not None and row.status != "revoked" and row.auto_merge_at is not None
            and (row.auto_merge_version == expected_auto_merge(row)
                 or row.auto_merge_version in EARLIER_AUTO_MERGE[row.method]))


def merge_unenforced(row: RepoAccess | None) -> bool:
    """Согласие на автослияние дано с нынешним текстом: защиту ветки, которую GitHub не применяет (закрытый репозиторий
    на бесплатном тарифе), препятствием не считаем. Прежний текст обещал при настроенной защите не сливать вовсе."""
    return row is not None and auto_merge_on(row) and row.auto_merge_version == expected_auto_merge(row)


def set_auto_merge(db: Session, client_id, user_id, enabled: bool, version: str | None = None) -> RepoAccess:
    """Включить (с версией текста согласия из кабинета) или выключить автослияние PR статей (Issue #755).
    ConnectError: not_connected 409 (доступа нет), consent_outdated 409 (кабинет открыт со старым текстом).
    Выключение действует сразу: публикатор читает флаг перед каждым слиянием."""
    hold_place(db, client_id, user_id)
    row = get(db, client_id, lock=True)
    if row is None or row.status == "revoked":
        db.rollback()
        raise ConnectError("not_connected", 409)
    expected = expected_auto_merge(row)
    if enabled and version != expected:
        db.rollback()
        raise ConnectError("consent_outdated", 409)
    was = auto_merge_on(row)
    if enabled:
        row.auto_merge_at, row.auto_merge_version = now(), expected
    else:
        row.auto_merge_at, row.auto_merge_version = None, None
    row.updated_at = now()
    _audit(db, client_id, user_id, "repo.auto_merge", enabled=enabled, was=was,
           version=expected if enabled else None)
    db.commit()
    return row


def rewrap_all(db: Session) -> tuple[int, int]:
    """После смены TOKEN_ENC_KEY: перешифровать токены новым ключом."""
    rows = select(RepoAccess).where(RepoAccess.token_enc.is_not(None))
    return crypto.rewrap_rows(db, rows, lambda row: [("token_enc", row.client_id, PROVIDER, _aad_field(row.repo))])


def _iso(value):
    return value.isoformat() if value is not None else None


def _app_view() -> dict:
    """Подключение через GitHub App Echo AI: доступно ли на сервере, версия текста согласия, страница приложения."""
    on = app_gh.configured()
    return {"app_available": on, "app_consent_version": APP_CONSENT_VERSION,
            "app_page": app_gh.page_url() if on else None}


def _proposal_view(row: RepoAccess) -> dict | None:
    """Предложение для кабинета простыми полями: где появятся файлы, адрес статьи и пример существующей статьи,
    источник, уверенность и коды причин для команды. Сведения проверки целиком видит только админка."""
    prop = row.format_proposal
    if not isinstance(prop, dict) or row.format_proposed_at is None:
        return None
    fmt = prop.get("format") if isinstance(prop.get("format"), dict) else None
    ev = prop.get("evidence") if isinstance(prop.get("evidence"), dict) else {}
    return {"proposed_at": _iso(row.format_proposed_at), "hash": proposal_hash(prop), "source": prop.get("source"),
            "confidence": prop.get("confidence"), "reasons": list(prop.get("reasons") or [])[:20],
            "product_code": "product_code" in (prop.get("warnings") or []),
            "dir": fmt.get("dir") if fmt else None, "file": fmt.get("file") if fmt else None,
            "url": fmt.get("url") if fmt else None, "body": fmt.get("body") if fmt else None,
            "sample_url": ev.get("sample_url") if isinstance(ev.get("sample_url"), str) else None,
            "needs_article": format_wait(row) == "article", "stale": _proposal_stale(row)}


def view(row: RepoAccess | None, client_state: str, consented: str | None = None) -> dict:
    """Для кабинета: без токена, только маска (у доступа через приложение маски и срока нет). consented: версия согласия
    нынешнего доступа (consent_version): больше не действует (consent_valid), значит клиент подтверждает новый текст
    (consent_current false)."""
    if row is None or row.status == "revoked":
        return {"status": "none", "reason": row.reason if row is not None else None, "method": None,
                "consent_version": CONSENT_VERSION, "auto_merge": False, "auto_merge_outdated": False,
                "auto_merge_unenforced": False,
                "auto_merge_version": AUTO_MERGE_VERSION, **_app_view()}
    app = row.method == METHOD_APP
    expected, merge_expected = expected_consent(row), expected_auto_merge(row)
    return {"status": client_state, "reason": row.reason, "repo": row.repo, "method": row.method,
            "version": shown_version.of(row),
            "token_mask": None if app else "…" + (row.token_last4 or ""),
            "expires_at": _iso(row.token_expires_at), "checked_at": _iso(row.checked_at),
            "format": row.format if row.format_confirmed_at else None, "consent_version": expected,
            "format_source": row.format_source if row.format_confirmed_at else None,
            "proposal": _proposal_view(row),
            "consent_current": consent_valid(row, consented),
            # автослияние: действует ли, и было ли согласие с прежним текстом (тогда клиент подтверждает заново)
            "auto_merge": auto_merge_on(row),
            "auto_merge_outdated": row.auto_merge_at is not None and not auto_merge_on(row),
            "auto_merge_unenforced": merge_unenforced(row),
            "auto_merge_version": merge_expected, **_app_view()}
