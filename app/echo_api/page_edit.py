"""Правка вышедших страниц сайта через его репозиторий (Issue #1359, docs/PAGE-EDIT.md).

Echo AI сам меняет `title` и `description` в файле уже вышедшей страницы или ставит в ее тексте ссылку на другую
страницу сайта, которую Google еще не читал: предложение «было / станет», согласие человека, запрос на слияние (PR) в
репозиторий сайта, слияние, проверка живой страницы, откат.

Правила:
- Включена вместе с подключением репозитория у всех (_by_connection, решения 1638 и 1639). Выключенное человеком само
  не включается: снова включает кнопка (page_edit_setting, версии OWNER_VERSIONS).
- Правку согласует человек: владелец проекта или, если владелец это разрешил (staff_allowed), сотрудник Echo AI из
  админки. Согласие привязано к предпросмотру (preview_sha) и к версии файла (before_blob): файл изменился до согласия,
  до PR или до слияния: ничего не сливается, нужен новый предпросмотр.
- Без согласия на каждую правку Echo AI меняет только заголовок и описание слабых страниц и только при включении
  с подключением или нынешнем тексте разрешения (auto_allowed, признак auto): что и когда менять, решает page_improve,
  а все проверки здесь те же.
- Править можно только страницу по адресу формата статей (`format.url`), файл которой есть в каталоге формата. Главная,
  другие страницы, чужой хост и другие файлы невозможны. Живая страница должна показывать то же, что в файле: иначе
  правка файла не изменила бы то, что видит поиск.
- Ссылка (page_links) ставится только в простой абзац файла и только на открытую для поиска страницу того же сайта;
  место сервер подбирает по словам и проверяет заново, что бы ни прислал кабинет. Моделей нет (решение 2).
- Ссылки можно согласовать списком (approve_links): согласие то же, на каждый показанный предпросмотр. Дальше они ждут
  очереди (состояние opening с пометкой QUEUED) и уходят на сайт в пределах MAX_ACTIVE и MAX_PER_DAY.
- Сливает Echo AI только PR, где один наш коммит, один файл и ровно согласованный текст (RepoChannel.merge_own). Коммит
  владельца в PR, защита ветки или отказ GitHub: сливает он сам, мы только следим.
- Откат это второй PR с прежними байтами и только если файл все еще такой, каким сделали его мы. Разрешение для отката
  владельцу не нужно: это его явное действие, возвращающее прежнее. Сотруднику нужно.
- Состояние двигает `advance` под арендой строки: после согласия, кнопкой «Проверить» и обходом раз в минуту в процессе
  API. Таймер публикатора не участвует. Сети под блокировкой базы нет.
Журнал клиента (audit_log), а у действий сотрудника еще и журнал платформы: действие, код и номер PR, без текстов и
адресов.
"""
import hashlib
import json
import logging
import math
import os
import re
import sys
import threading
import time
import uuid
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import timedelta
from typing import Any
from urllib.parse import unquote, urlsplit

from sqlalchemy import and_, func, not_, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from echo_api import (
    access,
    client_seat,
    crypto,
    github_app,
    job_health,
    page_trials,
    query_norm,
    repo_access,
    repo_reach,
    service_hold,
    site_blog,
    work_access,
)
from echo_api.models import (
    AppUser,
    Article,
    AuditLog,
    Client,
    PageEdit,
    PageEditSetting,
    PageTask,
    PageWatchPage,
    Publication,
    RepoBlobApproval,
    Site,
    now,
)
from echo_api.publishing import live_page, page_file, page_links, restore_guard
from echo_api.publishing.github_repo import GitHubClient, blob_sha
from echo_api.publishing.page_file import PageFileError
from echo_api.publishing.page_repo import PageRepo, PageRepoError
from echo_api.publishing.repo_format import RepoFormat

log = logging.getLogger("echo_api.page_edit")

# версия текста разрешения (блок page-edit-text в web/src/pageEdit.ts): меняется вместе с текстом. Нынешний разрешает
# еще и правки без согласия на каждую (auto_allowed)
PERMISSION_VERSION = "2026-12-24.1"
# что разрешали прежние тексты сами по себе: по 2026-12-23.1 каждую правку согласует сотрудник или владелец, по
# 2026-12-22.2 только владелец. Пока репозиторий подключен, это не важно: разрешено все, что не выключил
# человек (_by_connection)
STAFF_VERSIONS = ("2026-12-23.1", PERMISSION_VERSION)
OWNER_VERSIONS = ("2026-12-22.2", *STAFF_VERSIONS)
NO_CHOICE = "none"  # строка есть, а о правке страниц человек не решал: действует то, что принято при подключении
PROPOSAL_TTL = timedelta(hours=72)
MAX_PER_DAY = 10  # согласованных правок на сайт за 24 часа
MAX_PER_HOUR = 30  # предпросмотров на сайт в час: каждый читает репозиторий и страницу
MAX_OPEN = 20  # предложений, ждущих согласия
MAX_ACTIVE = 3  # одновременно открытых PR правок
LIST_LIMIT = 60
GITHUB_BUDGET = 40.0  # секунд на один шаг с GitHub; в проходе их не больше шести, поэтому аренда с запасом
LEASE = timedelta(minutes=6)
OPEN_TRIES = 8  # временных сбоев подряд при открытии PR, дальше failed
PR_MAX_AGE = timedelta(days=14)  # старше: сами не сливаем и не проверяем, только кнопка
READ_LAG = timedelta(hours=1)  # столько после слияния прежний файл в ветке считаем отставшим чтением
LIVE_ALERT = timedelta(hours=48)  # слито, а страница прежняя: говорим, что могла упасть сборка
LIVE_MAX = timedelta(days=14)
MAX_READS = 4  # одновременных чтений для предпросмотра на процесс: поток запроса ждет GitHub и сайт
CHECK_INTERVAL = 10  # секунд между нажатиями «Проверить»
LINK_PAUSE = 3.0  # секунд между предложениями ссылок одного клиента
LINK_SHOWN = ("url", "title", "mode", "text", "before", "after")  # что из links видит кабинет
SOURCES = 3  # страниц с местом для ссылки в одном ответе
SOURCES_READ = 6  # и сколько файлов ради них читаем
SOURCES_TIME = 30.0  # секунд на подбор: дальше отдаем то, что нашли
LINKS_FROM = 5  # ссылок, поставленных нами с одной страницы: дальше сами ее не предлагаем
MERGE_DELAYS = (30, 120, 600, 1800, 3 * 3600, 12 * 3600)  # секунд до следующей проверки открытого PR
LIVE_DELAYS = (60, 120, 300, 900, 3600, 3 * 3600, 12 * 3600)  # и живой страницы после слияния
QUEUED = "queued"  # пометка в error у opening: согласовано списком, к GitHub еще не обращались
QUEUE_WAIT, QUEUE_PAUSED = 60, 1800  # секунд до следующей попытки: заняты места; исчерпаны сутки или работа остановлена
WRAP_SHARE = 1 / 2  # сами выбираем слова абзаца, только если в них половина темы: иначе анкор слишком общий
ACTIVE = ("opening", "open")  # есть или вот-вот будет PR
MOVING = ("opening", "open", "merged")  # состояния, которые двигает advance
SWEEP_INTERVAL, SWEEP_FIRST, SWEEP_BATCH, WORKERS = 60, 75, 20, 2


class Refused(Exception):
    """Действие отклонено. code для кабинета, status HTTP."""

    def __init__(self, code: str, status: int = 409, **extra):
        super().__init__(code)
        self.code, self.status, self.extra = code, status, extra


class Deps:
    """Внешние вызовы: GitHub и живая страница. Тесты подменяют (настоящих запросов нет)."""

    transport = None

    def factory(self):
        from echo_api.database import session_factory

        return session_factory()

    def repo(self, token: str, repo: str, fmt: RepoFormat, **kw) -> PageRepo:
        return PageRepo(GitHubClient(token, repo, transport=self.transport, budget=GITHUB_BUDGET), fmt, **kw)

    def gateway(self):
        return github_app.get_gateway()

    def head(self, url: str) -> live_page.Head:
        return live_page.head(url)


class Runner:
    def __init__(self, workers: int = WORKERS):
        self._pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="page-edit")

    def submit(self, fn) -> None:
        self._pool.submit(fn)


class InlineRunner:
    """Для тестов: выполняет сразу."""

    def submit(self, fn) -> None:
        fn()


_runner, _deps = Runner(), Deps()
_READS = threading.BoundedSemaphore(MAX_READS)
_LINK_AT: dict[uuid.UUID, float] = {}  # клиент -> когда было прошлое предложение ссылки (процесс API один)
_LINK_LOCK = threading.Lock()


def get_runner():
    return _runner


def get_deps():
    return _deps


# ---------- служебное ----------

def site_of(db: Session, client_id) -> Site | None:
    return db.scalar(select(Site).where(Site.client_id == client_id))


def _audit(db: Session, client_id, user_id, action: str, edit: PageEdit | None = None, staff: bool = False,
           **detail) -> None:
    """Действие сотрудника пишется и в журнал платформы, той же транзакцией."""
    role = "admin" if staff else "client" if user_id else "system"
    db.add(AuditLog(client_id=client_id, actor_user_id=user_id, actor_role=role,
                    action="page_edit." + action, object_id=str(edit.id) if edit is not None else "", detail=detail))
    if staff:
        access.audit(db, db.get(AppUser, user_id), "page_edit." + action, edit.id if edit is not None else "",
                     client=str(client_id), **detail)


def _lock(db: Session, site_id) -> None:
    """Пределы, согласия и разрешение сайта решаются по одному. Держим строку сайта, а не отдельный замок: ее же первой
    берут подключение репозитория и смена адреса, поэтому встречных ожиданий нет. Клиент раньше сайта, как в put_site:
    вставка правки все равно возьмет его строку. key_share: чужие вставки со ссылкой на сайт не ждут."""
    db.execute(select(Client.id).join(Site, Site.client_id == Client.id).where(Site.id == site_id)
               .with_for_update(read=True, key_share=True, of=Client))
    db.execute(select(Site.id).where(Site.id == site_id).with_for_update(key_share=True))


def _queued():
    """Согласовано списком и ждет очереди."""
    return and_(PageEdit.status == "opening", func.coalesce(PageEdit.error, "") == QUEUED)


def _seconds(value: timedelta):
    return text("interval '%d seconds'" % value.total_seconds())


def _keys(fmt: RepoFormat) -> dict[str, str]:
    return {ours: key for ours, key in fmt.fields if ours in page_file.LIMITS}


def _edit_keys(keys: dict[str, str], tokens) -> dict[str, str]:
    """Ключи шапки для этой правки: к обычным добавлен ключ заголовка для поиска, если правка его меняет."""
    return {**keys, **{name: name for name in tokens if name in page_file.SEARCH_KEYS}}


def _search_only(tokens) -> bool:
    """Правка меняет заголовок для поиска, а заголовок статьи остается."""
    return "title" not in tokens and any(name in page_file.SEARCH_KEYS for name in tokens)


_SITE_TAIL = re.compile(r"\s?[|·•]|\s-\s|\s?::")  # чем сборщики отделяют название сайта; после norm_text


def _one_plus_site(longer: str, shorter: str) -> bool:
    """longer это shorter с приставкой вроде названия сайта: «Кухни | Сайт», «Сайт | Кухни»."""
    if longer.startswith(shorter) and _SITE_TAIL.match(longer[len(shorter):]):
        return True
    return longer.endswith(shorter) and re.search(r"(?:[|·•]|\s-|::)\s?$", longer[:-len(shorter)]) is not None


def _stands_apart(page: str, title: str) -> bool:
    """Заголовок стоит в `<title>` отдельным куском после разделителя, а не внутри фразы."""
    return re.search(r"(?:[|·•:]|\s-)\s?%s(?:$|\s?[|·•:]|\s-\s)" % re.escape(title), page) is not None


def _other_titles(e: PageEdit) -> list[dict]:
    """Заголовки для поиска, которые правка меняет вместе с заголовком статьи, если прежние (у возврата новые) тексты
    у них разные: человек согласует и их."""
    out: list[dict] = []
    for key in page_file.SEARCH_KEYS:
        if key in e.after_tokens:
            pair = {"before": page_file.value_of(e.before_tokens[key]),
                    "after": page_file.value_of(e.after_tokens[key])}
            if pair != {"before": e.before_title, "after": e.after_title} and pair not in out:
                out.append(pair)
    return out


def _title_names(fields: dict, extra: dict, page_title: str) -> tuple[str, ...]:
    """Какие ключи шапки менять, чтобы новый заголовок встал в `<title>` живой страницы. Пусто: его задает не этот файл.
    Заголовок для поиска другой и стоит в `<title>`: меняем только его, заголовок самой статьи остается. По странице не
    понять, какой из двух она показывает (они равны или один это другой с названием сайта): меняем оба."""
    same = live_page.norm_text
    page, title = same(page_title), same(fields["title"].value)
    found = {key: value for key, f in extra.items() if (value := same(f.value)) and value in page}
    first = {key: value for key, value in found.items() if page.startswith(value)}
    if title not in page:  # значение не с начала может быть названием сайта, а не заголовком
        search, both = first, []
    else:
        both = [key for key, value in found.items()
                if value == title or page == value and _one_plus_site(value, title)
                or page == title and _one_plus_site(title, value)]  # за ними еще хвост: показан более длинный
        search = {key: value for key, value in found.items() if key not in both and title in value}
        first = {key: value for key, value in first.items() if key not in both}
        if first and not search and not page.startswith(title):
            if _stands_apart(page, title):
                return ()  # «ключ | заголовок статьи»: что из них название сайта, не понять
            search = first  # заголовок статьи попал в страницу как слово из названия сайта
    if search:
        shown = max(search.values(), key=len)
        return tuple(key for key, value in search.items() if value == shown)
    return ("title", *both) if title in page else ()


def _choice(db: Session, site_id) -> PageEditSetting | None:
    """Что человек сам решил о правке страниц. None: не решал."""
    row = db.get(PageEditSetting, site_id, populate_existing=True)
    return None if row is None or row.version == NO_CHOICE else row


def setting(db: Session, site: Site) -> PageEditSetting:
    """Строка разрешений сайта. Новая говорит то же, что и ее отсутствие: о правке человек не решал. Поэтому дата в ней не
    нынешняя: по дате решается, какие согласия действуют, и согласованная раньше правка остановилась бы. Без commit."""
    row = db.get(PageEditSetting, site.id, populate_existing=True)
    if row is None:
        row = PageEditSetting(site_id=site.id, client_id=site.client_id, enabled=False, version=NO_CHOICE,
                              changed_at=site.created_at)
        db.add(row)
    return row


def _by_connection(db: Session, site_id) -> bool:
    """Правка включена вместе с подключением репозитория (решение 1638), с каким бы текстом его ни подключили: прежним
    клиентам ее включил владелец Echo AI (решение 1639)."""
    client_id = db.scalar(select(Site.client_id).where(Site.id == site_id))
    row = repo_access.get(db, client_id) if client_id is not None else None
    return row is not None and row.status != "revoked"


def enabled(db: Session, site_id) -> bool:
    row = _choice(db, site_id)
    return _by_connection(db, site_id) if row is None else row.enabled and row.version in OWNER_VERSIONS


def _allowed(db: Session, site_id, versions: tuple[str, ...]) -> bool:
    """Выключил человек: нет. Иначе хватает подключения или одного из этих текстов, который принял нынешний владелец
    проекта. Проект передали другому человеку: принятое кнопкой он принимает сам."""
    row = _choice(db, site_id)
    if row is not None and not row.enabled:
        return False
    return _by_connection(db, site_id) or (
        row is not None and row.version in versions and row.changed_by is not None
        and client_seat.may_consent(db, row.client_id, row.changed_by))


def staff_allowed(db: Session, site_id) -> bool:
    """Правки согласует сотрудник Echo AI."""
    return _allowed(db, site_id, STAFF_VERSIONS)


def auto_allowed(db: Session, site_id) -> bool:
    """Заголовки и описания слабых страниц Echo AI меняет сам, без согласия на каждую правку (page_improve)."""
    return _allowed(db, site_id, (PERMISSION_VERSION,))


def _still_allowed(db: Session, edit: PageEdit) -> bool:
    """Разрешение, при котором правку согласовали, действует без перерыва: выключенное и включенное заново прежние
    согласия не возвращает (так обещает текст разрешения)."""
    row = db.get(PageEditSetting, edit.site_id, populate_existing=True)
    return (enabled(db, edit.site_id) and edit.approved_at is not None
            and (row is None or row.changed_at <= edit.approved_at)
            and (not edit.auto or auto_allowed(db, edit.site_id)))


def _access(db: Session, client_id):
    """(строка доступа, формат) действующего доступа к репозиторию нынешнего сайта. Refused: no_site, no_access,
    needs_action, no_format."""
    site = site_of(db, client_id)
    if site is None:
        raise Refused("no_site")
    state = repo_access.state(db, client_id)
    if state != "active":
        raise Refused("no_access" if state == "none" else state)
    row = repo_access.get(db, client_id)
    if row is None:
        raise Refused("no_access")
    return row, RepoFormat.parse(row.format, site.url)


def _open(db: Session, client_id, deps, write: bool) -> tuple[PageRepo, str, RepoFormat]:
    """Репозиторий сайта клиента ключом на чтение или запись. Транзакция закрывается: дальше идет сеть."""
    row, fmt = _access(db, client_id)
    repo, installation = row.repo, row.installation_id
    try:
        token = repo_access.token_for(row, write=write, gateway=deps.gateway())
    except crypto.KeyUnavailable:
        raise Refused("storage_unavailable", 503) from None
    except crypto.CryptoError:
        raise Refused("needs_action") from None
    except github_app.AppError as e:
        if e.permanent:
            repo_access.mark_problem(db, client_id, repo, e.code)
            raise Refused("needs_action") from None
        raise Refused("github_unavailable", 502) from None
    db.rollback()

    def problem(reason: str) -> None:
        if installation is not None:
            deps.gateway().forget(int(installation))
        with deps.factory()() as own:
            repo_access.mark_problem(own, client_id, repo, reason)

    return deps.repo(token, repo, fmt, on_access_problem=problem, app_rules=installation is not None), repo, fmt


def _stopped(db: Session, client_id) -> str | None:
    """Остановка, при которой в репозиторий клиента ничего не пишем: обслуживание, оплата, восстановление базы."""
    if service_hold.service_hold(db, client_id) is not None:
        return "service_hold"
    if not work_access.allows(db, client_id, "edit"):
        return "work_unavailable"
    if restore_guard.held_readonly(db):
        return "restore_hold"  # база из копии: уже слитое могло быть записано позже копии
    return None


def slug_of(fmt: RepoFormat, url: str) -> str:
    """Имя страницы по адресу. Только адрес формата статей на хосте сайта; косая в конце необязательна."""
    try:
        got, want = urlsplit((url or "").strip()), urlsplit(fmt.url)
        same = got.scheme == "https" and _netloc(got) == _netloc(want) and not got.query
    except ValueError:
        raise Refused("not_in_format", 422) from None
    before, _, after = want.path.partition("{slug}")
    path, tail = got.path.rstrip("/"), after.rstrip("/")
    slug = path[len(before):len(path) - len(tail)] if len(path) > len(before) + len(tail) else ""
    if not same or not slug or not path.startswith(before) or not path.endswith(tail) or not _plain(slug):
        raise Refused("not_in_format", 422)
    return slug


def in_format(fmt: RepoFormat, url: str) -> bool:
    try:
        return bool(slug_of(fmt, url))
    except Refused:
        return False


def _netloc(parts) -> str:
    """Хост для сравнения: кириллица и punycode это один сайт. Порт и логин остаются и дают несовпадение."""
    return parts.netloc.encode("idna").decode().lower() if len(parts.netloc) <= 253 else ""


def _plain(slug: str) -> bool:
    from echo_api.publishing.github_repo import _slug_ok

    return _slug_ok(slug)


# ---------- разрешение ----------

def check_version(version: str | None, current: str, repo: str | None, site_url: str | None) -> None:
    """Текст согласия нынешний. Кабинет прежней сборки не называет репозиторий и сайт: ему тоже обновить страницу."""
    if version != current or not repo or not site_url:
        raise Refused("consent_outdated")


def check_place(db: Session, client_id, repo: str | None, site_url: str | None, current: str | None) -> None:
    """Разрешение дают репозиторию и сайту, которые человек видел рядом с текстом (Issue #1563). Под замком сайта."""
    site = site_of(db, client_id)
    if site is None or repo != current or site_url != site.url:
        raise Refused("place_changed")


def set_permission(db: Session, *, client_id, user_id, on: bool, version: str | None, repo: str | None = None,
                   site_url: str | None = None) -> None:
    """Включить (с версией текста из кабинета, репозиторием и адресом сайта с того же экрана) или выключить.
    Выключение снимает предложения; открытый PR Echo AI больше не сливает."""
    site = site_of(db, client_id)
    if site is None:
        raise Refused("no_site")
    if on:
        check_version(version, PERMISSION_VERSION, repo, site_url)
    _lock(db, site.id)
    if on:
        db.expire_all()  # пока ждали строку сайта, могли подключить другой репозиторий или закрыть клиенту вход
        if not client_seat.may_consent(db, client_id, user_id):
            raise Refused("owner_only", 403)
        check_place(db, client_id, repo, site_url, _access(db, client_id)[0].repo)
    was = enabled(db, site.id)
    row = setting(db, site)
    if on and was:
        # уже включено, кнопкой или подключением: дату не двигаем, по ней решается, какие согласия действуют. Новый текст
        # только добавляет права (согласие сотрудника, правки без согласия на каждую): согласованное раньше идет дальше
        if row.version != PERMISSION_VERSION or row.changed_by != user_id:
            row.enabled, row.version, row.changed_by = True, PERMISSION_VERSION, user_id
            _audit(db, client_id, user_id, "permission", enabled=True, version=row.version)
        db.commit()
        return
    row.enabled, row.version = on, PERMISSION_VERSION if on else None
    row.changed_by, row.changed_at = user_id, now()
    _audit(db, client_id, user_id, "permission", enabled=on, version=row.version)
    if not on:
        _drop_proposed(db, site.id, "permission_off")
        from echo_api import page_improve  # page_improve -> page_edit: импорт на месте, без цикла

        page_improve.drop(db, client_id, site.id)
    db.commit()


def on_login_closed(db: Session, client_id, person_id, user_id) -> None:
    """Клиенту закрыли вход в кабинет, который ведет сотрудник (client_seat): согласия, которое он дал кнопкой, больше
    нет, и новый вход его не вернет. Правку, включенную подключением сайта, это не трогает. Без commit."""
    site = site_of(db, client_id)
    if site is None:
        return
    _lock(db, site.id)
    row = db.get(PageEditSetting, site.id, populate_existing=True)
    if row is not None and row.enabled and row.changed_by == person_id:
        row.changed_by = None
        _audit(db, client_id, user_id, "permission", version=row.version, reason="login_closed")


def _drop_proposed(db: Session, site_id, reason: str) -> None:
    db.execute(update(PageEdit).where(PageEdit.site_id == site_id, or_(PageEdit.status == "proposed", _queued()))
               .values(status="rejected", error=reason, next_at=None, approved_at=None))


def on_access_lost(db: Session, client_id, user_id, reason: str) -> None:
    """Доступ отключен, подключен другой репозиторий или сменился сайт: разрешение относилось к прежнему. Без commit:
    вызывающий (repo_access) сохраняет все одной транзакцией. Слитую правку можно проверить и без доступа."""
    site = site_of(db, client_id)
    if site is None:
        return
    _lock(db, site.id)
    row = db.get(PageEditSetting, site.id, populate_existing=True)
    if row is not None and row.enabled:  # не выбор человека: новое подключение включит правку само
        row.enabled, row.version, row.changed_by, row.changed_at = False, NO_CHOICE, user_id, now()
        _audit(db, client_id, user_id, "permission", enabled=False, reason=reason)
    _drop_proposed(db, site.id, reason)
    from echo_api import page_improve  # page_improve -> page_edit: импорт на месте, без цикла

    page_improve.drop(db, client_id, site.id)
    db.execute(update(PageEdit).where(PageEdit.site_id == site.id, PageEdit.status.in_(ACTIVE))
               .values(status="failed", error=reason, next_at=None))


# ---------- чтение страницы и предложение ----------

@contextmanager
def _reading(db: Session, client_id):
    """Чтение для предпросмотра: не чаще раза в CHECK_INTERVAL секунд на клиента и не больше MAX_READS сразу."""
    if not repo_access.allow_call(db, client_id):
        raise Refused("rate_limited", 429, retry_after=repo_access.CHECK_INTERVAL)
    with _slot():
        yield


@contextmanager
def _slot():
    if not _READS.acquire(blocking=False):
        raise Refused("busy", 503, retry_after=5)
    try:
        yield
    finally:
        _READS.release()


@contextmanager
def _reading_place(db: Session, client_id):
    """Чтение для предложения ссылки: место выбирают щелчком сразу после подбора, поэтому пауза своя и короткая."""
    db.rollback()
    with _LINK_LOCK:
        at = time.monotonic()
        if at - _LINK_AT.get(client_id, -LINK_PAUSE) < LINK_PAUSE:
            raise Refused("busy", 503, retry_after=int(LINK_PAUSE))
        _LINK_AT[client_id] = at
    with _slot():
        yield


def _read(db: Session, client_id, url: str, deps, auto: bool = False):
    slug_of(_access(db, client_id)[1], url)  # чужой адрес отклоняем до обращения к GitHub и расхода лимита
    with (_reading_on if auto else _reading)(db, client_id):  # пауза между чтениями нужна кнопкам человека
        return _read_now(db, client_id, url, deps)


def _read_now(db: Session, client_id, url: str, deps):
    """Файл страницы и то, что она показывает сейчас: (формат, имя репозитория, адрес, slug, файл, поля, ключи
    заголовка, шапка). Поле title это заголовок, который видит поиск, оно может лежать под ключом заголовка для поиска
    (_title_names). Refused, если правка файла не меняла бы то, что видит поиск."""
    _, fmt = _access(db, client_id)
    slug = slug_of(fmt, url)
    repo, name, fmt = _open(db, client_id, deps, write=False)
    try:
        page = repo.read(slug)
        fields = page_file.read(page.data, _keys(fmt))
        extra = page_file.search_titles(page.data, _keys(fmt))
    except PageRepoError as e:
        raise Refused(e.code, 502 if e.transient else 409) from None
    except PageFileError as e:
        raise Refused(e.code) from None
    finally:
        repo.close()
    if "title" not in fields:
        raise Refused("no_key")
    address = fmt.page_url(slug)
    head = deps.head(address)
    if head.state != live_page.OK:
        raise Refused("page_" + head.state, 502 if head.state == live_page.NOT_READY else 409)
    names = _title_names(fields, extra, head.title)
    if not names:
        raise Refused("title_not_used")
    fields = {**fields, **{key: extra[key] for key in names if key in extra}}
    fields["title"] = fields[names[0]]
    return fmt, name, address, slug, page, fields, names, head


def _description_works(fields, head, keys) -> bool:
    """Описание можно менять: страница отдает именно то, что в файле. В файле его нет: можно добавить, если ключ
    описания назван в формате статей; берет ли его сайт, покажет живая проверка."""
    if "description" not in fields:
        return "description" in keys
    return (head.description is not None
            and live_page.norm_text(fields["description"].value) == live_page.norm_text(head.description))


def _require_on(db: Session, client_id, staff: bool = False, auto: bool = False) -> Site:
    site = site_of(db, client_id)
    if site is None:
        raise Refused("no_site")
    stopped = _stopped(db, client_id)
    if stopped is not None:
        raise Refused(stopped)
    if not enabled(db, site.id):
        raise Refused("permission_off")
    if staff and not staff_allowed(db, site.id):
        raise Refused("staff_not_allowed")
    if auto and not auto_allowed(db, site.id):
        raise Refused("auto_not_allowed")
    if repo_reach.edits_stopped(db, client_id):
        raise Refused("site_not_updated")
    return site


def ready(db: Session, client_id) -> bool:
    """Правку сейчас можно предложить: разрешение действует, доступ к репозиторию есть, работа не остановлена."""
    try:
        _require_on(db, client_id)
        _access(db, client_id)
    except Refused:
        return False
    return True


def read_page(db: Session, *, client_id, url: str, deps, staff: bool = False, auto: bool = False) -> dict:
    """Нынешние заголовок и описание страницы для формы. Ничего не пишет. auto: еще и текст статьи (text), по которому
    пишут новый заголовок."""
    _require_on(db, client_id, staff, auto)
    fmt, _, address, _, page, fields, names, head = _read(db, client_id, url, deps, auto)
    works = _description_works(fields, head, _keys(fmt))
    return {**({"text": _article_text(page, head)} if auto else {}),
            "url": address, "file_sha": page.blob, "title": fields["title"].value, "page_title": head.title[:500],
            "description": fields["description"].value if "description" in fields else None,
            "description_editable": works, "search_title": "title" not in names,
            "other_titles": list(dict.fromkeys(fields[key].value for key in names
                                               if fields[key].value != fields["title"].value))}


PARAGRAPH = "\n\n"


def _article_text(page, head: live_page.Head) -> str:
    """Текст статьи без меню и подвала: абзацы файла, которые страница показывает. Чего на странице нет, то не
    опубликовано и дальше не идет. Разметку не разобрать (.mdx, блочные теги, одни списки): куски между пустыми
    строками. Видимый текст страницы вместо файла не годится: он одной строкой в нижнем регистре вместе с подвалом,
    имен людей в нем не найти (page_improve.no_personal)."""
    text = page_links.decode(page.data)  # шапку этого файла _read уже разобрал
    try:
        paras = [p.text for p in page_links.paragraphs(text)] if page.path.endswith(".md") else []
    except PageFileError:
        paras = []
    seen = _shown_whole(paras, head)
    return PARAGRAPH.join(seen or _shown_whole(re.split(r"\n[ \t\r]*\n", text[page_file.body_start(text):]), head))


def _shown_whole(paras: list[str], head: live_page.Head) -> list[str]:
    return [shown for p in paras if (shown := page_links.shown(p)) and _on_page(p, head, whole=True)]


def propose(db: Session, *, client_id, user_id, url: str, title: str | None, description: str | None, file_sha: str,
            deps, staff: bool = False, auto: bool = False) -> PageEdit:
    """Предпросмотр «было / станет». file_sha: версия файла, которую человек видел в форме. auto: предлагает
    page_improve, человек правку не видел."""
    site = _require_on(db, client_id, staff, auto)
    site_id = site.id
    _not_control(db, client_id, url)
    _limits(db, site_id)
    try:
        want = {name: page_file.normalize(name, raw)
                for name, raw in (("title", title), ("description", description)) if raw is not None}
    except PageFileError as e:
        raise Refused(e.code, 422) from None
    fmt, repo, address, slug, page, fields, names, head = _read(db, client_id, url, deps, auto)
    if page.blob != file_sha:
        raise Refused("stale")
    same = live_page.norm_text
    want = {name: value for name, value in want.items()
            if name not in fields or same(value) != same(fields[name].value)}
    if not want:
        raise Refused("no_change")
    if "description" in want and not _description_works(fields, head, _keys(fmt)):
        raise Refused("description_not_used")
    if "title" in want and same(want["title"]) in same(head.title) and same(want["title"]) not in same(
            fields["title"].value):
        raise Refused("title_not_used")  # страница уже показывает новый заголовок: он берется не из этого поля
    tokens = {key: page_file.token_of(value) for name, value in want.items()
              for key in (names if name == "title" else (name,))}
    try:
        after = page_file.replace(page.data, _edit_keys(_keys(fmt), tokens), tokens)
    except PageFileError as e:
        raise Refused(e.code) from None
    before = {name: f.value for name, f in fields.items()}
    edit = PageEdit(
        id=uuid.uuid4(), client_id=client_id, site_id=site_id, kind="edit", url=address, slug=slug, repo=repo,
        path=page.path, before_title=before["title"], after_title=want.get("title", before["title"]),
        before_description=before.get("description"),
        after_description=want.get("description", before.get("description")),
        before_tokens={name: fields[name].token if name in fields else None for name in tokens},
        after_tokens=tokens, before_blob=page.blob, after_blob=blob_sha(after), mark=uuid.uuid4().hex,
        status="proposed", auto=auto, proposed_by=user_id, preview_sha="",
        expires_at=now() + PROPOSAL_TTL)
    return _save(db, edit, user_id, staff=staff, fields=sorted(want))


def _save(db: Session, edit: PageEdit, user_id, check=None, staff: bool = False, **detail) -> PageEdit:
    """Записать предложение. Пока читали репозиторий и сайт, все могло измениться: проверяем заново под блокировкой."""
    client_id, site_id = edit.client_id, edit.site_id
    edit.preview_sha = preview_sha(edit)
    _lock(db, site_id)
    try:
        _require_on(db, client_id, staff, edit.auto)  # выключили или остановили, пока читали
        _limits(db, site_id)
        _sweep_expired(db, site_id)
        if (_access(db, client_id)[0].repo or "").lower() != edit.repo.lower():
            raise Refused("needs_action")
        if check is not None:
            check()
        db.add(edit)
        db.flush()
    except IntegrityError:
        db.rollback()
        raise Refused("already_open") from None
    except Refused:
        db.rollback()
        raise
    if edit.auto:
        detail["auto"] = True
    _audit(db, client_id, user_id, "proposed", edit, staff, **detail)
    db.commit()
    return edit


# ---------- внутренние ссылки ----------

def _target(fmt: RepoFormat, url: str) -> str:
    """Страница, на которую ставим ссылку: любая страница того же сайта, кроме главной."""
    try:
        return fmt.page_url(slug_of(fmt, url))
    except Refused:
        pass
    try:
        got = urlsplit((url or "").strip())
        same = got.scheme == "https" and _netloc(got) == _netloc(urlsplit(fmt.url))
        same = same and not got.query and not got.fragment
        parts = unquote(got.path).split("/")
        same = same and not {".", ".."} & set(parts) and "" not in parts[1:-1]
        page_links.href_of(got.geturl())  # адрес, который не записать в файл без потерь
    except (ValueError, PageFileError):
        same = False
    if not same or not got.path.strip("/") or len(url) > 500:
        raise Refused("bad_target", 422)
    return got.geturl()


def _target_topic(deps, address: str) -> str:
    """Заголовок страницы, на которую ведет ссылка. Закрытой от поиска или мертвой странице ссылка не поможет."""
    head = deps.head(address)
    if head.state != live_page.OK:
        raise Refused("target_" + head.state, 502 if head.state == live_page.NOT_READY else 409)
    if head.robots & {"noindex", "none"}:
        raise Refused("target_closed")
    return page_links.clean(head.h1 or head.title)[:500]


def _source_head(deps, address: str, target: str) -> live_page.Head:
    """Живая страница, с которой ссылаемся: открыта, поиск идет по ее ссылкам, ссылки на target еще нет."""
    head = deps.head(address)
    if head.state != live_page.OK:
        raise Refused("page_" + head.state, 502 if head.state == live_page.NOT_READY else 409)
    if head.robots & {"noindex", "nofollow", "none"}:
        raise Refused("source_closed")
    if page_links.page_id(target) in head.links:
        raise Refused("already_linked")
    return head


def _source_file(repo: PageRepo, slug: str):
    page = repo.read(slug)
    if not page.path.endswith(".md"):
        raise PageRepoError("file_unsupported")  # в .mdx абзац может оказаться кодом
    return page


@contextmanager
def _reading_on(db: Session, client_id):
    """Чтение без паузы: второе в том же запросе или обход page_improve, который считает чтения сам."""
    db.rollback()
    with _slot():
        yield


def _sources(db: Session, client_id, site_id, fmt: RepoFormat, target: str, topic: str) -> list[tuple[str, str]]:
    """[(slug, заголовок)] страниц раздела статей, которые Google уже держит в индексе («Страницы в поиске»), ближе по
    теме первыми. Редкое на сайте слово весит больше. Страница с незаконченной правкой или с LINKS_FROM нашими ссылками
    не предлагается, как и контрольная страница идущей проверки ссылок."""
    from echo_api import page_watch

    titles = page_watch._titles(db, client_id)
    taken: Counter[str] = Counter()
    for path_slug, status, links in db.execute(select(PageEdit.slug, PageEdit.status, PageEdit.links).where(
            PageEdit.site_id == site_id, PageEdit.kind == "edit",
            PageEdit.status.in_(("proposed", "opening", "open", "merged", "verified")))):
        taken[path_slug] += LINKS_FROM if status in ("proposed", "opening", "open") else 1 if links else 0
    found, arms = {}, page_trials.arms(page_trials.running(db, client_id))
    for url in db.scalars(select(PageWatchPage.url).where(
            PageWatchPage.client_id == client_id, PageWatchPage.bucket == page_watch.INDEXED)
            .order_by(PageWatchPage.url)):
        title = titles.get(page_watch.url_key(url))
        if arms.get(page_watch.url_key(url)) == "control":
            continue
        try:
            slug = slug_of(fmt, url)
        except Refused:
            continue
        if title and taken[slug] < LINKS_FROM and page_links.page_id(url) != page_links.page_id(target):
            found[slug] = title
    stems = {slug: query_norm.query_stemset(title) for slug, title in found.items()}
    seen = Counter(s for one in stems.values() for s in one)
    want = query_norm.query_stemset(topic)
    score = {slug: sum(math.log(1 + len(stems) / seen[s]) for s in one & want) for slug, one in stems.items()}
    return [(slug, found[slug]) for slug in sorted(found, key=lambda k: (-score[k], k)) if score[slug] > 0]


def _source_read_by_google(db: Session, client_id, address: str) -> None:
    """Проверка страниц знает, что Google этой страницы не держит: ссылку с нее он не увидит."""
    from echo_api import page_watch

    bucket = db.scalar(select(PageWatchPage.bucket).where(
        PageWatchPage.client_id == client_id, PageWatchPage.url.in_(_spellings(address))).limit(1))
    if bucket is not None and bucket != page_watch.INDEXED:
        raise Refused("source_not_read")


def _not_control(db: Session, client_id, target: str) -> None:
    """Контрольную страницу идущей проверки ссылок (page_trials) не правим, и ссылку на нее не ставим: сравнить
    стало бы не с чем."""
    if page_trials.is_control(db, client_id, target):
        raise Refused("trial_control")


def find_links(db: Session, *, client_id, url: str, source: str | None, deps, reading=_reading,
               skip: frozenset[str] = frozenset(), staff: bool = False, failed: list[str] | None = None) -> dict:
    """Где поставить ссылку на страницу url: места на страницах, которые Google уже читает, или на названной source.
    skip: страницы, которые не предлагать. failed: сюда идут причины, по которым страницы пропущены. Ничего не пишет."""
    site_id = _require_on(db, client_id, staff).id
    fmt = _access(db, client_id)[1]
    target = _target(fmt, url)
    _not_control(db, client_id, target)
    chosen = slug_of(fmt, source) if source else None
    if chosen is not None:
        if page_links.page_id(fmt.page_url(chosen)) == page_links.page_id(target):
            raise Refused("same_page", 422)
        _source_read_by_google(db, client_id, fmt.page_url(chosen))
        _not_control(db, client_id, fmt.page_url(chosen))
    with reading(db, client_id):
        topic = _target_topic(deps, target)
        slugs = [(chosen, "")] if chosen else [
            s for s in _sources(db, client_id, site_id, fmt, target, topic) if s[0] not in skip]
        out: dict[str, Any] = {"url": target, "title": topic, "sources": []}
        if not slugs:
            db.rollback()
            return out
        repo, _, fmt = _open(db, client_id, deps, write=False)
        deadline = time.monotonic() + SOURCES_TIME
        try:
            for slug, title in slugs[:SOURCES_READ]:
                if len(out["sources"]) >= SOURCES or time.monotonic() > deadline:
                    break
                try:
                    out["sources"].append(_source_places(repo, deps, fmt, slug, title, target, topic))
                except (PageRepoError, PageFileError, Refused) as e:
                    if chosen is not None:
                        status = e.status if isinstance(e, Refused) else 502 if getattr(e, "transient", False) else 409
                        raise Refused(e.code, status) from None
                    if failed is not None:
                        failed.append(e.code)
                    if getattr(e, "transient", False):
                        break  # GitHub не отвечает: остальные файлы он тоже не отдаст
        finally:
            repo.close()
    return out


def _source_places(repo, deps, fmt: RepoFormat, slug: str, title: str, target: str, topic: str) -> dict:
    page = _source_file(repo, slug)
    if page_links.has(page.data, target):
        raise Refused("already_linked")
    works = [(p, _place_works(page.data, p, target)) for p in page_links.places(page.data, topic)]
    if not any(para for _, para in works):
        raise Refused("no_place")
    address = fmt.page_url(slug)
    head = _source_head(deps, address, target)
    places = [p for p, para in works if para and _on_page(para, head)]
    if not places:
        raise Refused("text_not_used")
    return {"url": address, "title": title or head.h1 or head.title, "file_sha": page.blob,
            "places": [{"mode": p.mode, "at": p.at, "text": p.text, "before": p.before, "after": p.after}
                       for p in places]}


def _place_works(data: bytes, place: page_links.Place, target: str) -> str | None:
    """Абзац места, которое потом примет propose_link; None: такое место не показываем."""
    try:
        para = page_links.locate(data, place.mode, place.at, place.text)[1]
        page_links.add(data, place, target)
    except PageFileError:
        return None
    return para


def _on_page(para: str, head: live_page.Head, whole: bool = False) -> bool:
    """Живая страница показывает этот абзац файла: его начало, whole: весь."""
    return live_page.norm_text(page_links.shown(para))[:None if whole else live_page.MAX_FRAGMENT] in head.text


def propose_link(db: Session, *, client_id, user_id, url: str, source: str, file_sha: str, mode: str, at: int,
                 text: str, deps, reading=_reading_place, check=None, staff: bool = False) -> PageEdit:
    """Предпросмотр ссылки со страницы source на страницу url. Место назвал кабинет, проверяем его заново."""
    site_id = _require_on(db, client_id, staff).id
    _limits(db, site_id)
    fmt = _access(db, client_id)[1]
    target, slug = _target(fmt, url), slug_of(fmt, source)
    address = fmt.page_url(slug)
    if page_links.page_id(address) == page_links.page_id(target):
        raise Refused("same_page", 422)
    _source_read_by_google(db, client_id, address)
    for page in (target, address):
        _not_control(db, client_id, page)
    with reading(db, client_id):
        topic = _target_topic(deps, target)
        repo, name, fmt = _open(db, client_id, deps, write=False)
        try:
            page = _source_file(repo, slug)
        except PageRepoError as e:
            raise Refused(e.code, 502 if e.transient else 409) from None
        finally:
            repo.close()
        if page.blob != file_sha:
            raise Refused("stale")
        try:
            place, para = page_links.locate(page.data, mode, at, text)
            after, ops = page_links.add(page.data, place, target)
        except PageFileError as e:
            raise Refused(e.code, 422 if e.code == "bad_value" else 409) from None
        head = _source_head(deps, address, target)
    if not _on_page(para, head):
        raise Refused("text_not_used")
    label = page_links.clean(head.h1 or head.title)[:500]  # только подпись карточки: шапку файла ссылка не трогает
    edit = PageEdit(
        id=uuid.uuid4(), client_id=client_id, site_id=site_id, kind="edit", url=address, slug=slug, repo=name,
        path=page.path, before_title=label, after_title=label, before_tokens={}, after_tokens={},
        links=[{"url": target, "title": topic, "mode": place.mode, "text": place.text,
                "before": place.before, "after": place.after, "ops": ops}],
        before_blob=page.blob, after_blob=blob_sha(after), mark=uuid.uuid4().hex,
        status="proposed",
        proposed_by=user_id, preview_sha="", expires_at=now() + PROPOSAL_TTL)
    return _save(db, edit, user_id, check, staff, fields=["link"])


def auto_link(db: Session, *, client_id, user_id, url: str, deps, staff: bool = False) -> PageEdit:
    """Сервер сам выбирает страницу и место для ссылки на url и готовит предпросмотр. На сайте ничего не меняется."""
    site_id = _require_on(db, client_id, staff).id
    _limits(db, site_id)
    target = _target(_access(db, client_id)[1], url)

    def free() -> None:
        if page_trials.has_link(db, client_id, target):
            raise Refused("link_exists")

    free()
    # отклоненное человеком второй раз не предлагаем
    skip = frozenset(slug for slug, links in db.execute(select(PageEdit.slug, PageEdit.links).where(
        PageEdit.site_id == site_id, PageEdit.kind == "edit", PageEdit.status == "rejected",
        PageEdit.error.is_(None), PageEdit.links.is_not(None)))
        if any(page_links.page_id(link["url"]) == page_links.page_id(target) for link in links or ()))
    failed: list[str] = []
    found = find_links(db, client_id=client_id, url=target, source=None, deps=deps, reading=_reading_place, skip=skip,
                       staff=staff, failed=failed)
    best = _best_place(found)
    if best is None:
        # у прочитанных страниц нет файлов в основной ветке: либо там нет исходников статей, либо остались одни рубрики
        raise Refused("sources_not_in_repo" if failed and set(failed) == {"file_not_found"} else "no_sources")
    source, place = best
    return propose_link(db, client_id=client_id, user_id=user_id, url=target, source=source["url"],
                        file_sha=source["file_sha"], mode=place["mode"], at=place["at"], text=place["text"], deps=deps,
                        reading=_reading_on, check=free, staff=staff)


def _best_place(found: dict) -> tuple[dict, dict] | None:
    """Страницы идут от самой близкой по теме, у каждой место с лучшими словами первым. Слова абзаца берем, когда в них
    не меньше половины темы (WRAP_SHARE), иначе абзац «Читайте также» с заголовком страницы: он тему называет точно."""
    want = query_norm.query_stemset(found["title"])
    for mode in (page_links.WRAP, page_links.LINE):
        for source in found["sources"]:
            for place in source["places"]:
                common = len(query_norm.query_stemset(place["text"]) & want)
                if place["mode"] == mode and (mode == page_links.LINE or common >= WRAP_SHARE * len(want)):
                    return source, place
    return None


def _changed(e: PageEdit, data: bytes, keys) -> bytes:
    """Файл после правки e. PageFileError, если этот файл так изменить нельзя."""
    for link in e.links or ():
        data = (page_links.take if e.kind == "rollback" else page_links.put)(data, link["ops"])
    return page_file.replace(data, _edit_keys(keys, e.after_tokens), e.after_tokens) if e.after_tokens else data


def preview_sha(e: PageEdit) -> str:
    """Что именно видел владелец: страница, файл, версии и тексты."""
    return hashlib.sha256(json.dumps(
        [e.url, e.repo.lower(), e.path, e.before_blob, e.after_blob, e.before_title, e.after_title,
         e.before_description, e.after_description, *([e.links] if e.links else [])],
        ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def _limits(db: Session, site_id) -> None:
    mine = select(func.count()).select_from(PageEdit).where(PageEdit.site_id == site_id, PageEdit.kind == "edit")
    if (db.scalar(mine.where(PageEdit.created_at > func.now() - text("interval '1 hour'"))) or 0) >= MAX_PER_HOUR:
        raise Refused("hourly_limit", 429, retry_after=600)
    if (db.scalar(mine.where(PageEdit.status == "proposed", PageEdit.expires_at > func.now())) or 0) >= MAX_OPEN:
        raise Refused("too_many_open")


def _sweep_expired(db: Session, site_id) -> None:
    db.execute(update(PageEdit).where(PageEdit.site_id == site_id, PageEdit.status == "proposed",
                                      PageEdit.expires_at < func.now()).values(status="expired"))


def _own(db: Session, client_id, edit_id) -> PageEdit:
    """Правка этого проекта под блокировкой строки и сайта."""
    try:
        eid = uuid.UUID(str(edit_id))
    except ValueError:
        raise Refused("not_found", 404) from None
    site_id = db.scalar(select(PageEdit.site_id).where(PageEdit.id == eid, PageEdit.client_id == client_id))
    if site_id is None:
        raise Refused("not_found", 404)
    _lock(db, site_id)
    _sweep_expired(db, site_id)
    return db.scalars(select(PageEdit).where(PageEdit.id == eid, PageEdit.client_id == client_id).with_for_update()
                      .execution_options(populate_existing=True)).one()


def reject(db: Session, *, client_id, user_id, edit_id, staff: bool = False) -> PageEdit:
    edit = _own(db, client_id, edit_id)
    if edit.status != "proposed" and not _in_queue(edit):  # из очереди убрать можно: к GitHub еще не обращались
        db.commit()
        raise Refused("not_proposed")
    # снятое из очереди на сайт не уходило: в суточный предел не идет
    edit.status, edit.error, edit.next_at, edit.approved_at = "rejected", None, None, None
    _audit(db, client_id, user_id, "rejected", edit, staff)
    db.commit()
    return edit


def approve(db: Session, *, client_id, user_id, edit_id, sha: str, deps, runner, staff: bool = False,
            auto: bool = False) -> PageEdit:
    """Согласие владельца или сотрудника на именно этот предпросмотр. PR открывает поток, файл перед этим
    читается заново. auto: свою же правку отправляет page_improve, согласием служит разрешение владельца."""
    edit = _own(db, client_id, edit_id)
    try:
        if edit.auto != auto:
            raise Refused("not_proposed")  # правку page_improve человек не согласует, а он не согласует чужую
        _agreeable(db, client_id, edit, sha, staff)
        _require_slot(db, edit.site_id)
        if _used_today(db, edit.site_id) >= MAX_PER_DAY:
            raise Refused("daily_limit", 429, retry_after=3600)
    except Refused:
        db.commit()  # отметки expired сохраняются
        raise
    edit.status, edit.approved_by, edit.approved_at, edit.next_at = "opening", user_id, now(), now()
    _audit(db, client_id, user_id, "approved", edit, staff)
    db.commit()
    _task(db, edit, user_id)
    _submit(edit.id, runner, deps)
    return edit


def _agreeable(db: Session, client_id, edit: PageEdit, sha: str, staff: bool) -> None:
    """Согласие относится к действующему предложению и ровно к тому, что человек видел."""
    if edit.status == "expired":
        raise Refused("expired")
    if edit.status != "proposed":
        raise Refused("not_proposed")
    if sha != edit.preview_sha:
        raise Refused("preview_changed")
    _require_on(db, client_id, staff, edit.auto)
    _require_repo(db, client_id, edit)
    for page in (edit.url, _queue_item(edit)[1]):
        _not_control(db, client_id, page)  # проверка могла начаться после предложения


def approve_links(db: Session, *, client_id, user_id, items: list[tuple[str, str]], deps, runner,
                  staff: bool = False) -> list:
    """Одно согласие на список ссылок [(id, preview_sha)]: на все показанные или ни на одну. На сайт они уходят по
    очереди в тех же пределах, что и согласованные по одной."""
    wanted = {str(edit_id).lower(): sha for edit_id, sha in items}
    if not items or len(wanted) != len(items) or len(items) > MAX_OPEN:
        raise Refused("bad_list", 422)
    edits = [_own(db, client_id, edit_id) for edit_id in sorted(wanted)]
    if len({edit.id for edit in edits}) != len(items):  # один id в двух написаниях
        raise Refused("bad_list", 422)
    try:
        for edit in edits:
            if not edit.links or edit.kind != "edit":
                raise Refused("bad_list", 422)
            _agreeable(db, client_id, edit, wanted.get(str(edit.id), ""), staff)
    except Refused:
        db.commit()  # отметки expired сохраняются
        raise
    for edit in edits:
        edit.status, edit.error, edit.approved_by = "opening", QUEUED, user_id
        edit.approved_at = edit.next_at = now()
        _audit(db, client_id, user_id, "approved", edit, staff, listed=len(edits))
    ids = [edit.id for edit in edits]
    db.commit()
    for edit_id in ids[:MAX_ACTIVE]:  # остальное возьмет обход
        _submit(edit_id, runner, deps)
    return ids


def _in_queue(edit: PageEdit) -> bool:
    return edit.status == "opening" and edit.error == QUEUED


def _used_today(db: Session, site_id) -> int:
    """Правок, начатых или слитых за сутки. Ждущие очереди не считаются: на сайт они еще не ушли."""
    day = func.now() - text("interval '24 hours'")
    return db.scalar(select(func.count()).select_from(PageEdit).where(
        PageEdit.site_id == site_id, PageEdit.kind == "edit", not_(_queued()),
        or_(PageEdit.approved_at > day, PageEdit.merged_at > day, PageEdit.status.in_(ACTIVE)))) or 0


def _require_repo(db: Session, client_id, edit: PageEdit) -> None:
    if (_access(db, client_id)[0].repo or "").lower() != edit.repo.lower():
        raise Refused("repo_changed")


def _require_slot(db: Session, site_id) -> None:
    moving = db.scalar(select(func.count()).select_from(PageEdit).where(
        PageEdit.site_id == site_id, PageEdit.status.in_(ACTIVE), not_(_queued())))
    if (moving or 0) >= MAX_ACTIVE:
        raise Refused("in_progress")


def start_rollback(db: Session, *, client_id, user_id, edit_id, deps, runner, staff: bool = False,
                   auto: bool = False) -> PageEdit:
    """Вернуть прежние заголовок и описание или убрать ссылку вторым PR. Само нажатие и есть согласие. Владельцу
    разрешение для этого не нужно, сотруднику и page_improve (auto: свою правку, после которой стало хуже) нужно."""
    edit = _own(db, client_id, edit_id)
    try:
        if edit.kind != "edit" or edit.status not in ("merged", "verified"):
            raise Refused("wrong_state")
        stopped = _stopped(db, client_id)
        if stopped is not None:
            raise Refused(stopped)
        if staff and not staff_allowed(db, edit.site_id):
            raise Refused("staff_not_allowed")
        if auto and not (edit.auto and auto_allowed(db, edit.site_id)):
            raise Refused("auto_not_allowed")
        _require_repo(db, client_id, edit)
        _require_slot(db, edit.site_id)
        back = PageEdit(
            id=uuid.uuid4(), client_id=client_id, site_id=edit.site_id, kind="rollback", rollback_of=edit.id,
            url=edit.url, slug=edit.slug, repo=edit.repo, path=edit.path, before_title=edit.after_title,
            after_title=edit.before_title, before_description=edit.after_description,
            after_description=edit.before_description, before_tokens=edit.after_tokens, after_tokens=edit.before_tokens,
            links=edit.links,
            before_blob=edit.after_blob, after_blob=edit.before_blob, mark=uuid.uuid4().hex, status="opening",
            auto=auto, proposed_by=user_id, approved_by=user_id, approved_at=now(), next_at=now(), preview_sha="",
            expires_at=now() + PROPOSAL_TTL)
        back.preview_sha = preview_sha(back)
        db.add(back)
        db.flush()
    except IntegrityError:
        db.rollback()
        raise Refused("already_open") from None
    except Refused:
        db.commit()
        raise
    _audit(db, client_id, user_id, "rollback", back, staff)
    db.commit()
    _submit(back.id, runner, deps)
    return back


def check(db: Session, *, client_id, edit_id, deps, runner) -> PageEdit:
    """Проверить сейчас: PR и живую страницу."""
    edit = _own(db, client_id, edit_id)
    try:
        if edit.status not in MOVING:
            raise Refused("wrong_state")
        if edit.checked_at is not None and now() - edit.checked_at < timedelta(seconds=CHECK_INTERVAL):
            raise Refused("rate_limited", 429, retry_after=CHECK_INTERVAL)
    except Refused:
        db.commit()
        raise
    edit.next_at = now()
    db.commit()
    _submit(edit.id, runner, deps)
    return edit


def _submit(edit_id, runner, deps) -> None:
    try:
        runner.submit(lambda: advance(edit_id, deps))
    except Exception:  # noqa: BLE001 - пул не принял: правку возьмет обход, next_at уже стоит
        log.warning("правка страниц: проход не поставлен в очередь")


# ---------- проход ----------

def advance(edit_id, deps) -> str:
    """Один проход: открыть PR, слить, проверить страницу. Возвращает состояние после него. Исключений нет: сбой
    оставляет состояние, следующий проход повторит (все шаги находят уже сделанное)."""
    try:
        with deps.factory()() as db:
            got = db.scalar(update(PageEdit).where(
                PageEdit.id == edit_id, PageEdit.status.in_(MOVING),
                or_(PageEdit.lease_until.is_(None), PageEdit.lease_until < func.now()))
                .values(lease_until=func.now() + _seconds(LEASE), checked_at=func.now()).returning(PageEdit.id))
            db.commit()
            if got is None:
                return "busy"
            try:
                return _Pass(db, edit_id, deps).run()
            finally:
                db.rollback()
                db.execute(update(PageEdit).where(PageEdit.id == edit_id).values(lease_until=None))
                db.commit()
    except Exception:  # noqa: BLE001 - база или ошибка в коде: аренда истечет, обход повторит
        log.warning("правка страниц: сбой прохода (%s)", type(sys.exc_info()[1]).__name__)
        return "error"


class _Pass:
    """Один проход под арендой. self.edit это копия строки вне сессии: сеть идет без открытой транзакции."""

    def __init__(self, db: Session, edit_id, deps):
        self.db, self.id, self.deps = db, edit_id, deps
        self._load()

    def _load(self) -> None:
        self.db.expire_all()
        self.edit = self.db.scalars(select(PageEdit).where(PageEdit.id == self.id)).one()
        self.db.expunge(self.edit)
        self.db.rollback()

    def _to(self, status: str, error: str | None = None, *, delay: float | None = None, **values) -> str:
        """Условная запись: только из состояния, с которого начат шаг. Пока шла сеть, правку могли снять (отключили
        доступ, подключили другой репозиторий): тогда ничего не пишем. Сначала _lock: журнал возьмет строку клиента,
        а смена адреса и удаление данных идут от клиента к правкам, встречный порядок дал бы взаимную блокировку."""
        e = self.edit
        _lock(self.db, e.site_id)
        values.update(status=status, error=error,
                      next_at=None if delay is None else func.now() + text("interval '%d seconds'" % delay))
        done = self.db.scalar(update(PageEdit).where(PageEdit.id == self.id, PageEdit.status == e.status)
                              .values(**values).returning(PageEdit.id))
        if done is None:
            self.db.rollback()
        elif status != e.status:
            _audit(self.db, e.client_id, None, status, e, error=error, pr=values.get("pr_number") or e.pr_number)
        self.db.commit()
        self._load()
        return self.edit.status

    def _write_stop(self) -> str | None:
        """Почему сейчас нельзя писать в репозиторий: перечитывается перед каждой записью."""
        e = self.edit
        self.db.rollback()
        stopped: str | None
        if self.db.scalar(select(PageEdit.status).where(PageEdit.id == self.id)) != e.status:
            stopped = "cancelled"
        else:
            stopped = _stopped(self.db, e.client_id)
        if stopped is None and e.kind == "edit" and not _still_allowed(self.db, e):
            stopped = "permission_off"
        if stopped is None:
            try:
                _require_repo(self.db, e.client_id, e)
            except Refused as r:
                stopped = r.code
        self.db.rollback()
        return stopped

    def _merge_stop(self) -> str | None:
        """Почему сейчас нельзя сливать: еще и сайт не показывает правок (repo_reach). Возврат прежнего не ждет."""
        stop = self._write_stop()
        if stop is None and self.edit.kind == "edit":
            stop = "site_not_updated" if repo_reach.edits_stopped(self.db, self.edit.client_id) else None
            self.db.rollback()
        return stop

    def run(self) -> str:
        if self.edit.status == "opening" and self._opening() != "open":
            return self.edit.status
        if self.edit.status == "open" and self._following() != "merged":
            return self.edit.status
        return self._live() if self.edit.status == "merged" else self.edit.status

    def _repo(self) -> PageRepo:
        """Репозиторий, для которого согласовали правку. Подключили другой: к нему с чужим номером PR не обращаемся."""
        repo, name, _ = _open(self.db, self.edit.client_id, self.deps, write=True)
        if name.lower() != self.edit.repo.lower():
            repo.close()
            raise Refused("repo_changed")
        return repo

    # PR
    def _opening(self) -> str:
        if _in_queue(self.edit) and not self._release():
            return self.edit.status
        e = self.edit
        stop = self._write_stop()
        if stop == "cancelled":
            return e.status
        try:
            repo = self._repo()
        except Refused as r:
            return self._retry(r.code) if r.status >= 500 else self._to("failed", stop or r.code)
        try:
            if stop is None:
                page = repo.read(e.slug)
                data = self._ours(page, _keys(repo._fmt))
                if data is None and page.blob != e.after_blob:  # равна after_blob: PR мог успеть слиться
                    return self._outdated(repo)
                stop = self._write_stop()  # пока читали, могли выключить
            if stop is not None:
                return self._stop_opening(repo, stop)
            title, body = _pull_text(e)
            number, _ = repo.propose(mark=e.mark, path=e.path, before_blob=e.before_blob, data=data or b"",
                                     title=title, body=body)
            return self._to("open", pr_number=number, tries=0, delay=0)
        except PageRepoError as err:
            if err.transient:
                return self._retry(err.code)
            if err.code != "stale":
                return self._to("failed", err.code)
            try:
                return self._outdated(repo)
            except PageRepoError as again:
                return self._retry(again.code)
        finally:
            repo.close()

    def _release(self) -> bool:
        """Очередь дошла до этой ссылки. Места считаются под блокировкой сайта, поэтому два прохода одно не займут.
        Слитая, но еще не показанная страницей правка место держит: сборка сайта сломалась, и очередь стоит, а не
        складывает на сайт непроверенное. Не доказано, что сайт показывает правки (repo_reach): место одно."""
        e = self.edit
        if now() - (e.approved_at or e.created_at) > PR_MAX_AGE:
            self._to("expired")
            return False
        _lock(self.db, e.site_id)
        paused = _stopped(self.db, e.client_id) is not None or _used_today(self.db, e.site_id) >= MAX_PER_DAY
        paused = paused or repo_reach.edits_stopped(self.db, e.client_id)
        places = 1 if repo_reach.one_by_one(self.db, e.client_id) else MAX_ACTIVE
        try:
            _access(self.db, e.client_id)
        except Refused:  # доступ чинят в «Подключениях»: согласие из-за этого не сгорает
            paused = True
        if paused:
            self._to("opening", QUEUED, delay=QUEUE_PAUSED)
            return False
        busy = self.db.scalar(select(func.count()).select_from(PageEdit).where(
            PageEdit.site_id == e.site_id, not_(_queued()),
            or_(PageEdit.status.in_(ACTIVE), and_(PageEdit.status == "merged", PageEdit.next_at.is_not(None))))) or 0
        if busy >= places:
            self._to("opening", QUEUED, delay=QUEUE_WAIT)
            return False
        self._to("opening", delay=0)
        if self.edit.status != "opening" or _in_queue(self.edit):
            return False  # пока ждали строку сайта, ссылку сняли
        _task(self.db, self.edit, self.edit.approved_by)
        return True

    def _ours(self, page, keys) -> bytes | None:
        """Новый файл, если нынешний ровно тот, что был в предпросмотре, и правка дает согласованную версию."""
        e = self.edit
        if page.path != e.path or page.blob != e.before_blob:
            return None
        try:
            data = _changed(e, page.data, keys)
        except PageFileError:
            return None
        return data if blob_sha(data) == e.after_blob else None

    def _outdated(self, repo) -> str:
        """Файл уже не тот. PR мог появиться, а ответ GitHub потеряться: свой открытый PR закрываем, слитый ведем."""
        e = self.edit
        found = repo.find(e.mark, e.path)
        if found is not None and found[1] == "merged":
            return self._to("open", pr_number=found[0], tries=0, delay=0)
        if found is not None and found[1] == "open":
            repo.withdraw(found[0], e.mark)
        return self._to("stale", "changed_since" if e.kind == "rollback" else "changed",
                        **({} if found is None else {"pr_number": found[0]}))

    def _stop_opening(self, repo, stop: str) -> str:
        """Писать нельзя. Если PR уже есть, показываем его владельцу: решает он, мы не сливаем."""
        if stop == "cancelled":
            return self.edit.status
        found = repo.find(self.edit.mark, self.edit.path)
        if found is None:
            return self._to("failed", stop)
        return self._to("open", stop, pr_number=found[0], tries=0, delay=MERGE_DELAYS[0])

    def _retry(self, code: str) -> str:
        tries = self.edit.tries + 1
        if tries >= OPEN_TRIES:
            return self._to("failed", code, tries=tries)
        return self._to("opening", code, tries=tries, delay=min(60 * 2 ** tries, 3600))

    def _wait(self, code: str | None) -> str:
        """PR открыт, ждем: слияния владельцем, проверок сборки или ответа GitHub."""
        n = min(self.edit.tries, len(MERGE_DELAYS) - 1)
        return self._to("open", code, tries=min(self.edit.tries + 1, 1000), delay=MERGE_DELAYS[n])

    def _following(self) -> str:
        e = self.edit
        try:
            repo = self._repo()
        except Refused as r:
            return self._wait(r.code)
        number = e.pr_number or 0  # у открытой правки номер есть всегда, номера 0 на GitHub нет
        try:
            seen = repo.pull(number, e.mark, e.path)
            if seen.state == "open":
                if now() - (e.approved_at or e.created_at) > PR_MAX_AGE:
                    return self._to("open", "pr_old")
                stop = self._merge_stop()
                if stop is not None:
                    return self._wait(stop)
                res = repo.merge_edit(number, mark=e.mark, path=e.path, before_blob=e.before_blob,
                                      after_blob=e.after_blob, title=_pull_text(e)[0],
                                      allowed=lambda: self._merge_stop() is None)
                if res.code == "base_changed":  # согласие было для прежней версии файла
                    return self._outdated(repo)
                if not res.merged:
                    # GitHub еще считает или PR только что изменился: решит следующий проход
                    return self._wait(None if res.code in ("not_open", "pending", "sha_changed") else res.code)
                seen = repo.pull(number, e.mark, e.path)
            if seen.state == "closed":
                return self._to("closed")
            if seen.state != "merged":  # слито, а чтение отстало: решит следующий проход
                return self._wait(None)
            return self._merged(seen, _keys(repo._fmt))
        except PageRepoError as err:
            return self._wait(err.code)
        finally:
            repo.close()

    def _merged(self, seen, keys) -> str:
        """Слито. Файл другой, но согласованное в нем есть (владелец потом поправил остальной текст): живую страницу
        проверяем. Значения не те: владелец изменил правку сам, проверять нечего."""
        e = self.edit
        at = seen.merged_at or now()
        if seen.file is not None and seen.file.blob == e.before_blob and now() - at < READ_LAG:
            return self._to("open", delay=MERGE_DELAYS[0])  # чтение ветки могло отстать от слияния: прочитаем еще раз
        if seen.file is None or not _holds(seen.file, e, keys):
            return self._to("diverged", "edited", merged_at=at)
        _lock(self.db, e.site_id)
        if seen.file.blob == e.after_blob:
            self._known_file()
        # прежнюю правку, которой в файле больше нет, на странице уже не увидеть: проверяем только новую
        same_file = (PageEdit.site_id == e.site_id, PageEdit.path == e.path, PageEdit.id != e.id)
        gone = [p.id for p in self.db.scalars(select(PageEdit).where(*same_file, PageEdit.status == "merged"))
                if not _holds(seen.file, p, keys)]
        self.db.execute(update(PageEdit).where(PageEdit.id.in_(gone), PageEdit.status == "merged")
                        .values(status="replaced", error=None, next_at=None))
        if e.rollback_of is not None:
            self.db.execute(update(PageEdit).where(PageEdit.id == e.rollback_of, PageEdit.client_id == e.client_id)
                            .values(status="rolled_back", error=None, next_at=None))
            if seen.file.blob == e.after_blob:  # файл снова такой, каким его сделала замененная правка: она действует
                back = (select(PageEdit.id).where(*same_file, PageEdit.kind == "edit", PageEdit.status == "replaced",
                                                  PageEdit.after_blob == e.after_blob)
                        .order_by(PageEdit.merged_at.desc()).limit(1).scalar_subquery())
                self.db.execute(update(PageEdit).where(PageEdit.id == back)
                                .values(status="merged", error=None, tries=0, next_at=now()))
        return self._to("merged", merged_at=at, tries=0, delay=LIVE_DELAYS[0])

    def _known_file(self) -> None:
        """Версия файла после правки известна тем, кто сверяет файлы сайта с нашими публикациями."""
        e = self.edit
        self.db.execute(update(Publication).where(
            Publication.client_id == e.client_id, Publication.channel == "site",
            Publication.repo_blob_sha == e.before_blob, Publication.article_id.in_(
                select(Article.id).where(Article.client_id == e.client_id, Article.slug == e.slug)))
            .values(repo_blob_sha=e.after_blob))
        # блог, который выкладываем сами (решение 895): этот переход «было -> стало» согласовал человек или, для правок
        # page_improve, разрешил владелец проекта, поэтому выкладка его не держит. Отклоненное человеком не меняется
        row = repo_access.get(self.db, e.client_id)
        if row is None or row.repository_id != site_blog.REPO_ID or not site_blog.blog_path(e.path):
            return
        decided = {"state": "approved", "decided_at": now(), "decided_by": e.approved_by}
        self.db.execute(insert(RepoBlobApproval).values(
            id=uuid.uuid4(), client_id=e.client_id, repository_id=row.repository_id, path=e.path,
            base_sha=e.before_blob, blob_sha=e.after_blob, first_seen_at=now(), last_seen_at=now(), **decided)
            .on_conflict_do_update(constraint="uq_repo_blob_approval", set_=decided,
                                   where=RepoBlobApproval.state == "pending"))

    # живая страница
    def _live(self) -> str:
        e = self.edit
        site = site_of(self.db, e.client_id)
        here = site is not None and _host(site.url) == _host(e.url)
        self.db.rollback()
        if not here:  # адрес сайта сменили: страницы прежнего больше не читаем
            return self._to("failed", "site_changed")
        head = self.deps.head(e.url)
        if head.state == live_page.OK and shows(e, head):
            done = self._to("verified", verified_at=now())
            _task_done(self.db, e.id)
            return done
        age = now() - (e.merged_at or e.created_at)
        if age > LIVE_MAX:
            return self._to("merged", "not_live")
        n = min(e.tries, len(LIVE_DELAYS) - 1)
        return self._to("merged", "not_live" if age > LIVE_ALERT else None, tries=min(e.tries + 1, 1000),
                        delay=LIVE_DELAYS[n])


def _host(url: str) -> str:
    return _netloc(urlsplit(url or "")).removeprefix("www.")


def _holds(file, e: PageEdit, keys) -> bool:
    if file.blob == e.after_blob:
        return True
    try:
        fields = page_file.read(file.data, _edit_keys(keys, e.after_tokens)) if e.after_tokens else {}
        linked = all(page_links.has(file.data, link["url"]) == (e.kind == "edit") for link in e.links or ())
    except PageFileError:
        return False
    return linked and all((fields[name].token if name in fields else None) == token
                          for name, token in e.after_tokens.items())


def shows(e: PageEdit, head: live_page.Head) -> bool:
    """Страница отдает новые значения. Новый заголовок бывает частью прежнего («SDR» и «SDR: обязанности»): тогда
    прежнего на странице быть не должно."""
    if e.links:
        return all((page_links.page_id(link["url"]) in head.links) == (e.kind == "edit") for link in e.links)
    same = live_page.norm_text
    title, old, new = same(head.title), same(e.before_title), same(e.after_title)
    if new not in title or (old != new and new in old and old in title):
        return False
    if e.after_description is None:  # вернули файл без описания: нашего на странице быть не должно
        return e.before_description is None or same(head.description or "") != same(e.before_description)
    return e.after_description == e.before_description or (
        head.description is not None and same(head.description) == same(e.after_description))


AGREED = "Правку проверил и согласовал человек: владелец проекта или, с его разрешения, сотрудник Echo AI."
# про заголовок одна фраза для правок человека и page_improve: репозиторий может быть открытым, а правка без согласия
# значит, что страница слабая по числам Google, эти выводы наружу не идут (решение 110)
ALLOWED = "Правка сделана с разрешения владельца проекта."


def _pull_text(e: PageEdit) -> tuple[str, str]:
    back = e.kind == "rollback"
    if e.links:
        return _link_pull_text(e, back)
    lines = ["Echo AI возвращает прежние заголовок и описание страницы." if back else
             "Echo AI меняет заголовок и описание вышедшей страницы. " + ALLOWED,
             "", "Страница: %s" % e.url, "Файл: `%s`" % e.path, ""]
    heading = "Заголовок для поиска" if _search_only(e.after_tokens) else "Заголовок"
    others = [("Заголовок для поиска", o["before"], o["after"]) for o in _other_titles(e)]
    for label, was, becomes in ((heading, e.before_title, e.after_title), *others,
                                ("Описание", e.before_description, e.after_description)):
        if was != becomes:
            lines += ["%s, было: %s" % (label, _quote(was)), "%s, станет: %s" % (label, _quote(becomes)), ""]
    lines.append("Остальной текст файла не меняется. Если правка не нужна, закройте запрос без слияния.")
    return ("Возврат заголовка: %s" if back else "Заголовок страницы: %s") % e.slug, "\n".join(lines)


def _link_pull_text(e: PageEdit, back: bool) -> tuple[str, str]:
    lines = ["Echo AI убирает ссылку, которую поставил раньше." if back else
             "Echo AI ставит в тексте страницы ссылку на другую страницу сайта. " + AGREED,
             "", "Страница: %s" % e.url, "Файл: `%s`" % e.path, ""]
    for link in e.links or ():
        lines += ["Ссылка ведет на: %s" % link["url"], "Слова ссылки: %s" % _quote(link["text"]), ""]
        if link["mode"] == page_links.LINE:
            what = "убирается" if back else "добавляется"
            lines += ["Абзац «%s...» %s целиком." % (page_links.LEAD.strip(": "), what), ""]
    lines.append("Остальной текст файла не меняется. Если правка не нужна, закройте запрос без слияния.")
    return ("Убрать ссылку: %s" if back else "Внутренняя ссылка: %s") % e.slug, "\n".join(lines)


def _quote(value: str | None) -> str:
    """Текст страницы внутри описания PR как код: упоминания и ссылки в нем GitHub не разбирает."""
    return "`%s`" % " ".join((value or "").replace("`", "'").split())


# ---------- очередь «Страницы в поиске» ----------

def _task(db: Session, edit: PageEdit, user_id) -> None:
    """Правку согласовали: ее пункт очереди взят в работу, визиты «до» запомнены (решение 1344)."""
    from echo_api import page_watch

    try:
        kind, address = _queue_item(edit)
        # кем человек согласовал, записано при согласии: до очереди могли пройти дни, а членство смениться
        role = db.scalar(select(AuditLog.actor_role).where(
            AuditLog.client_id == edit.client_id, AuditLog.object_id == str(edit.id),
            AuditLog.action == "page_edit.approved").order_by(AuditLog.id.desc()).limit(1)) or "system"
        for url in _spellings(address):
            try:
                return page_watch.decide(db, edit.client_id, url, kind, "in_work", user_id,
                                         role=role)
            except page_watch.WatchError:  # страницы нет в очереди
                db.rollback()
    except Exception:  # noqa: BLE001 - отметка в очереди вторична
        db.rollback()
        log.warning("правка страниц: пункт очереди не отмечен (%s)", type(sys.exc_info()[1]).__name__)


def _queue_item(edit: PageEdit) -> tuple[str, str]:
    """Пункт очереди, который закрывает правка: «Поставить ссылки» у страницы, на которую ведет ссылка, или
    «Переписать заголовок» у самой страницы."""
    return ("links", edit.links[0]["url"]) if edit.links else ("title", edit.url)


def _spellings(url: str) -> tuple[str, str]:
    """Карта сайта могла назвать страницу с косой чертой в конце или без."""
    return url, url[:-1] if url.endswith("/") else url + "/"


def _task_done(db: Session, edit_id) -> None:
    edit = db.get(PageEdit, edit_id, populate_existing=True)
    if edit is None or edit.kind != "edit" or edit.status != "verified":
        return
    kind, address = _queue_item(edit)
    db.execute(update(PageTask).where(PageTask.client_id == edit.client_id, PageTask.url.in_(_spellings(address)),
                                      PageTask.kind == kind, PageTask.status == "in_work").values(status="done"))
    db.commit()


# ---------- обход ----------

def due(db: Session, limit: int = SWEEP_BATCH) -> list:
    return list(db.scalars(select(PageEdit.id).where(
        PageEdit.status.in_(MOVING), PageEdit.next_at <= func.now(),
        or_(PageEdit.lease_until.is_(None), PageEdit.lease_until < func.now()))
        .order_by(PageEdit.next_at).limit(limit)))


def sweep_once(deps=None) -> int:
    """Проходы по очереди в потоке обхода: одна медленная страница задерживает только этот обход."""
    deps = deps or _deps
    with deps.factory()() as db:
        ids = due(db)
        db.rollback()
    results = [advance(edit_id, deps) for edit_id in ids]
    if results and set(results) == {"error"}:
        raise job_health.AllFailed()
    return len(ids)


def _sweep_loop(interval: int, first: int) -> None:
    time.sleep(first)
    while True:
        try:
            job_health.sweep("page_edit", sweep_once)
        except Exception:  # noqa: BLE001 - база недоступна: следующий обход
            log.warning("правка страниц: обход не выполнен (%s)", type(sys.exc_info()[1]).__name__)
        time.sleep(interval)


_sweeper_lock = threading.Lock()
_sweeper: threading.Thread | None = None


def sweep_enabled() -> bool:
    return os.getenv("ECHO_PAGE_EDIT_SWEEP", "on").strip().lower() != "off"


def start_sweeper(interval: int = SWEEP_INTERVAL, first: int = SWEEP_FIRST) -> bool:
    """Поток обхода в процессе API (служба одна). Выключатель ECHO_PAGE_EDIT_SWEEP=off."""
    global _sweeper
    on = sweep_enabled()
    job_health.watch("page_edit", on)
    if not on:
        return False
    with _sweeper_lock:
        if _sweeper is not None and _sweeper.is_alive():
            return False
        _sweeper = threading.Thread(target=_sweep_loop, args=(interval, first), name="page-edit-sweep", daemon=True)
        _sweeper.start()
    return True


# ---------- кабинет ----------

def _iso(value):
    return value.isoformat() if value else None


def edit_view(e: PageEdit, *, current_repo: str | None) -> dict:
    here = current_repo is not None and current_repo.lower() == e.repo.lower()
    status = "expired" if e.status == "proposed" and e.expires_at < now() else e.status
    if _in_queue(e):
        status = QUEUED
    return {"id": str(e.id), "kind": e.kind, "auto": e.auto, "url": e.url, "status": status,
            "error": None if status == QUEUED else e.error,
            "before_title": e.before_title, "after_title": e.after_title,
            "before_description": e.before_description, "after_description": e.after_description,
            "search_title": _search_only(e.after_tokens), "other_titles": _other_titles(e),
            "link": {k: e.links[0][k] for k in LINK_SHOWN} if e.links else None,
            "preview_sha": e.preview_sha,
            "pr_url": "https://github.com/%s/pull/%d" % (e.repo, e.pr_number) if e.pr_number else None,
            "created_at": _iso(e.created_at), "expires_at": _iso(e.expires_at), "approved_at": _iso(e.approved_at),
            "merged_at": _iso(e.merged_at), "verified_at": _iso(e.verified_at), "checked_at": _iso(e.checked_at),
            "can_approve": status == "proposed" and here and not e.auto, "can_reject": status in ("proposed", QUEUED),
            "can_check": status in MOVING,
            "can_rollback": e.kind == "edit" and e.status in ("merged", "verified") and here}


def view(db: Session, client_id) -> dict:
    """GET /api/site/page-edit. Ни сайт, ни GitHub не вызываются."""
    out: dict[str, Any] = {"available": False, "reason": None, "enabled": False, "staff": False, "auto": False,
                           "renew": False, "version": PERMISSION_VERSION, "repo": None, "site_url": None,
                           "url_pattern": None,
                           "limits": {"per_day": MAX_PER_DAY, **{k + "_max": v for k, v in page_file.LIMITS.items()}},
                           "reach": None, "edits": []}
    site, repo = site_of(db, client_id), None
    try:
        row, fmt = _access(db, client_id)
        out["available"], out["url_pattern"], repo = True, fmt.url, row.repo
        out["repo"], out["site_url"] = repo, site.url if site is not None else None
        out["reason"], out["reach"] = _stopped(db, client_id), repo_reach.view(db, client_id)
    except Refused as e:
        out["reason"] = e.code
    if site is None:
        return out
    out["enabled"], out["staff"] = enabled(db, site.id), staff_allowed(db, site.id)
    out["auto"] = auto_allowed(db, site.id)
    row_on = db.get(PageEditSetting, site.id)
    out["renew"] = not out["enabled"] and row_on is not None and row_on.enabled  # включали с прежним текстом
    # незаконченное первым: оно ждет человека или держит место на странице
    rows = db.scalars(select(PageEdit).where(PageEdit.site_id == site.id, PageEdit.client_id == client_id)
                      .order_by(PageEdit.status.in_(("proposed", *MOVING)).desc(), PageEdit.created_at.desc())
                      .limit(LIST_LIMIT).execution_options(populate_existing=True)).all()
    last: dict[str, PageEdit] = {}  # файл -> последняя слитая правка: вернуть можно только ее
    for edit in rows:
        if edit.kind == "edit" and edit.status in ("merged", "verified"):
            last[edit.path] = max(last.get(edit.path, edit), edit, key=lambda x: x.created_at)
    for edit in rows:
        item = edit_view(edit, current_repo=repo)
        item["can_rollback"] = item["can_rollback"] and last.get(edit.path) is edit
        out["edits"].append(item)
    return out
