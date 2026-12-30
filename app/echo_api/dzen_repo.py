"""Лента полных статей для Дзена файлом в репозитории сайта клиента (Issue #1938, docs/SITE-REPO.md, раздел 4б).

Дзен берет ленту только с домена сайта. Сайт из репозитория собирается не у нас, поэтому кладем в него один готовый файл
`public/dzen.xml`: Astro отдает каталог `public` как есть. Своему сборщику клиента (`custom`) сами не кладем: где у него
такие файлы, мы не знаем, там остается задание разработчику.

Правила:
- Только с отдельным разрешением (VERSION, блок dzen-repo-text в web/src/dzenRepo.ts). Дает его тот, кто решает
  (client_seat): владелец проекта, а в кабинете, который ведет сотрудник, вошедший клиент. Без него в репозиторий по
  этой части не уходит ни одного запроса. Прежнее согласие на статьи его не заменяет.
- Пишем ровно один файл с постоянным именем, своим PR, отдельным от статьи. Файл с этим именем уже есть, сайт уже
  отдает свою ленту или владелец поправил или удалил наш файл: останавливаемся и ничего не меняем (STOPS).
- Сливаем сами и сразу, с теми же проверками, что у правки страниц (PageRepo.merge_edit). Ветка защищена или в запросе
  есть чужой коммит: сливает владелец, мы ждем. Закрыл запрос: останавливаемся. Состав сменился, пока запрос ждал:
  дописываем тот же запрос, чтобы снятая статья не вышла.
- В ленте статьи, выпущенные нами в этот репозиторий, ровно согласованной версией. Состав и отбор призывов те же, что у
  ленты блога (publishing/dzen_text.py). Обновляем, когда состав изменился, и не чаще EVERY.
- Двигает состояние один обход в процессе API (dzen_sweep._loop). Метку запроса сохраняем до первого обращения к GitHub:
  после обрыва находим свой запрос, а не создаем второй. Сети под блокировкой базы нет.
"""
import logging
import sys
import uuid
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from urllib.parse import urlsplit

from sqlalchemy import and_, or_, select, update
from sqlalchemy.orm import Session

from echo_api import (
    alerts,
    blog,
    client_seat,
    dzen_feed,
    job_health,
    page_edit,
    publish_connection,
    repo_access,
    service_topics,
    tg_format,
)
from echo_api.database import session_factory
from echo_api.models import Article, AuditLog, Client, DzenRepoFeed, Publication, now
from echo_api.publishing import dzen_text, page_call
from echo_api.publishing.content import sha256_text
from echo_api.publishing.github_repo import blob_sha, repo_target
from echo_api.publishing.media import SCHEME
from echo_api.publishing.page_repo import ABSENT, PageRepo, PageRepoError
from echo_api.publishing.publisher import fit_target
from echo_api.publishing.repo_format import RepoFormat

log = logging.getLogger("echo_api.dzen_repo")

VERSION = "2026-12-29.1"  # версия текста разрешения: меняется вместе с ним
ON, OPEN, STOPPED, OFF = "on", "open", "stopped", "off"
ACTIVE = (ON, OPEN)
# дальше только по новому разрешению владельца
TAKEN, CHANGED, REMOVED, CLOSED, NO_FOLDER = "taken", "changed", "removed", "pr_closed", "no_folder"
STOPS = (TAKEN, CHANGED, REMOVED, CLOSED, NO_FOLDER)
NO_ARTICLES, SILENT, NOT_LIVE, GITHUB = "no_articles", "site_silent", "not_live", "github"
OWNER_MERGES = "owner_merges"  # запрос открыт, но слить его может только владелец
CHECKS = "checks"  # GitHub первый раз не дал слить: у репозитория могут идти свои проверки
PICTURES, PICTURE = 12, "https://echo-ai.tech/dzen/%d.png"  # картинки без надписей из плагина, раздает наш сайт
EVERY = timedelta(hours=6)
SOON, IDLE, HOUR, DAY = timedelta(minutes=5), timedelta(minutes=30), timedelta(hours=1), timedelta(days=1)
LIVE_WAIT = timedelta(hours=48)
BATCH = 20
TITLE = "Лента статей для Дзена"
BODY = ("Echo AI добавляет или обновляет один файл: `%s`. В нем статьи этого сайта, которые выпустил Echo AI: по этому "
        "файлу их берет Дзен. Другие файлы не меняются.\n\nНе нужен: закройте запрос без слияния, повторно Echo AI его "
        "не откроет. Выключить: кабинет Echo AI, «Подключения», «Дзен».")


@dataclass(frozen=True)
class Place:
    """Куда ляжет файл."""
    host: str
    repo: str
    path: str
    feed: str
    fmt: RepoFormat


def file_path(fmt: RepoFormat) -> str | None:
    """Файл ленты рядом с `src` сайта на Astro. None: где лежат готовые файлы, не знаем."""
    parts = fmt.dir.split("/")
    if fmt.generator != "astro" or "src" not in parts:
        return None
    return "/".join([*parts[:parts.index("src")], "public", "dzen.xml"])


def place(db: Session, client_id) -> Place | None:
    """None: сами ленту на этот сайт не поставим (блог на поддомене, WordPress, свой сборщик, доступа нет)."""
    if publish_connection.status(db, client_id)["kind"] != "repo" or repo_access.state(db, client_id) != "active":
        return None
    url, managed, _ = dzen_feed.place(db, client_id)
    row, site = repo_access.get(db, client_id), repo_access.site_of(db, client_id)
    host = urlsplit(url or "").hostname or ""
    if managed or url is None or row is None or not row.repo or site is None or not host.isascii() or "xn--" in host:
        return None  # ленту с кириллического домена Дзен не берет
    fmt = RepoFormat.parse(row.format, site.url)
    path = file_path(fmt)
    return Place(host, row.repo.lower(), path, url, fmt) if path is not None else None


def _agreed(db: Session, row: DzenRepoFeed) -> bool:
    return row.consent_version == VERSION and row.consent_by is not None \
        and client_seat.may_consent(db, row.client_id, row.consent_by)


def _allows(db: Session, row: DzenRepoFeed) -> bool:
    return row.status in ACTIVE and _agreed(db, row)


def _same(row: DzenRepoFeed, where: Place | None) -> bool:
    """Разрешение об этом же репозитории. where None: доступа сейчас нет, о другом репозитории это не говорит."""
    return where is None or (where.host, where.repo, where.path) == (row.host, row.repo, row.path)


def feeds(db: Session, client_id) -> bool:
    """Наш файл уже в основной ветке: статьи в Дзен отдаем мы."""
    row = db.get(DzenRepoFeed, client_id)
    return row is not None and row.base_blob is not None and _allows(db, row)


def view(db: Session, client_id) -> dict | None:
    """Для кабинета. None: сами не поставим и не ставили, остается задание разработчику. state: offer (можно
    разрешить), off (наш файл стоит, а разрешения больше нет), work (готовим), wait (запрос ждет владельца сайта),
    placed (файл в репозитории), stopped."""
    where, row = place(db, client_id), db.get(DzenRepoFeed, client_id)
    if row is None or row.status == OFF or not _agreed(db, row) or not _same(row, where) \
            or row.host != urlsplit(dzen_feed.place(db, client_id)[0] or "").hostname:
        ours = row is not None and row.base_blob is not None and _same(row, where)
        return None if where is None else {"state": "off" if ours else "offer", "reason": None, "path": where.path,
                                           "pull": None, "version": VERSION}
    state = "stopped" if row.status == STOPPED else "wait" if row.status == OPEN and row.reason == OWNER_MERGES \
        else "placed" if row.base_blob is not None else "work"
    pull = "https://github.com/%s/pull/%d" % (row.repo, row.pr_number) if state == "wait" and row.pr_number else None
    reason = "no_access" if where is None else row.reason
    if row.status in ACTIVE and page_edit._stopped(db, client_id) is not None:
        reason = "paused"
    return {"state": state, "reason": reason, "path": row.path, "pull": pull, "version": VERSION}


# ---------- разрешение ----------

def _audit(db: Session, client_id, user_id, action: str, **detail) -> None:
    db.add(AuditLog(client_id=client_id, actor_user_id=user_id, actor_role="client" if user_id else "system",
                    action="dzen_repo." + action, detail=detail))


def allow(db: Session, client_id, user_id, where: Place) -> None:
    """Владелец разрешил. Вызывают под блокировкой проекта. Прежний наш файл того же репозитория остается нашим."""
    row = db.scalar(select(DzenRepoFeed).where(DzenRepoFeed.client_id == client_id).with_for_update())
    if row is not None and not _same(row, where):
        db.delete(row)
        db.flush()
        row = None
    if row is None:
        row = DzenRepoFeed(client_id=client_id, host=where.host, repo=where.repo, path=where.path)
        db.add(row)
    elif _allows(db, row):
        return
    at = now()
    row.status = OPEN if row.mark is not None and row.next_blob is not None else ON
    row.reason = row.told_at = None
    row.consent_version, row.consent_by, row.consent_at = VERSION, user_id, at
    row.next_at = row.updated_at = at
    _audit(db, client_id, user_id, "on", version=VERSION)


def forbid(db: Session, client_id, user_id, *, lost: bool = False) -> None:
    """Выключить. Файл в репозитории остается, открытый запрос закроет обход. lost: доступа к репозиторию больше нет."""
    row = db.scalar(select(DzenRepoFeed).where(DzenRepoFeed.client_id == client_id).with_for_update())
    if row is None:
        return
    if row.status != OFF:
        _audit(db, client_id, user_id, "off")
    row.reason = None
    row.status, row.consent_version, row.consent_by, row.consent_at = OFF, None, None, None
    if lost:
        row.mark = row.pr_number = row.next_blob = None
    row.next_at = row.updated_at = now()


def on_login_closed(db: Session, client_id, person_id, user_id) -> None:
    """Клиенту закрыли вход в кабинет, который ведет сотрудник (client_seat): его разрешение снимается, и новый вход
    его не вернет. Без commit."""
    row = db.get(DzenRepoFeed, client_id, populate_existing=True)
    if row is not None and row.consent_by == person_id:
        forbid(db, client_id, user_id)


# ---------- состав ленты ----------

def build(db: Session, client_id, where: Place, *, empty: bool) -> bytes:
    """Файл ленты из согласованных статей, вышедших в этот репозиторий. Пусто: показывать нечего. empty: наш файл уже
    стоит, поэтому и без статей отдаем ленту: снятая статья не должна остаться в нем."""
    client = db.get_one(Client, client_id)
    rows = db.execute(
        select(Article, Publication).join(Publication, Publication.article_id == Article.id)
        .where(Article.client_id == client_id, Publication.client_id == client_id, Publication.channel == "site",
               Publication.mode == "auto", Publication.status == "published",
               Publication.target == fit_target(repo_target(where.repo, where.fmt.dir)))
        .order_by(Publication.published_at, Article.slug)).all()
    offers = service_topics.ids(db, client_id, [art for art, _ in rows])
    items = []
    for n, (art, pub) in enumerate(rows):  # номер считаем и у снятых: картинка вышедшей статьи не меняется
        # страницы под отрасль и услугу это предложения, а не статьи; у статьи с картинками из ее каталога адрес
        # решает сборка сайта; у вышедшей с правками владельца согласованный текст уже не тот, что на сайте
        if pub.published_at is not None and art.withdrawn_at is None and not art.segment \
                and art.id not in offers and art.approved_sha256 == art.content_sha256 \
                and pub.last_reason not in ("owner_edited", "version_unchecked") and SCHEME not in art.html \
                and sha256_text(art.html) == art.html_sha256:
            items.append(dzen_text.Item(
                url=where.fmt.page_url(art.slug), title=art.title, description=art.meta_description, html=art.html,
                at=pub.published_at, image=PICTURE % (n % PICTURES + 1), call=page_call.as_html(pub.feed_call_text)))
    me = dzen_text.Voice(blog.blog_title(client), "https://" + where.host, where.fmt.url.split("{slug}")[0])
    return dzen_text.feed(items, me, empty=empty)


# ---------- обход ----------

class Deps(page_edit.Deps):
    """Внешние вызовы. Тесты подменяют."""
    reader = staticmethod(dzen_feed.check)
    notify = staticmethod(alerts.send)

    def repo(self, token: str, repo: str, fmt: RepoFormat, **kw) -> PageRepo:
        """В тексте разрешения: ветка защищена, принимает владелец. Поэтому и правила, которые статьям не мешают, здесь
        защита. Бесплатный тариф закрытого репозитория защитой не считаем: GitHub ее там не применяет."""
        return super().repo(token, repo, fmt, **{**kw, "app_rules": False})


def due(db: Session, at: datetime, limit: int = BATCH) -> list[uuid.UUID]:
    return list(db.scalars(select(DzenRepoFeed.client_id).where(
        DzenRepoFeed.next_at <= at,
        or_(DzenRepoFeed.status.in_(ACTIVE), and_(DzenRepoFeed.status == OFF, DzenRepoFeed.mark.is_not(None))))
        .order_by(DzenRepoFeed.next_at).limit(limit)))


@dataclass(frozen=True)
class _Row:
    """Снимок строки: сеть идет без базы."""
    status: str
    reason: str | None
    repo: str
    path: str
    consent_at: datetime | None
    mark: str | None
    pr_number: int | None
    next_blob: str | None
    base_blob: str | None
    merged_at: datetime | None
    seen_at: datetime | None
    live_at: datetime | None
    told_at: datetime | None


class _Step:
    """Один проект за один проход."""

    def __init__(self, factory, client_id, at: datetime, deps):
        self.factory, self.client_id, self.at, self.deps = factory, client_id, at, deps
        self.row: _Row
        self.where: Place

    def save(self, wait: timedelta, **values) -> bool:
        """False: пока шла сеть, разрешение сняли или дали заново, наш итог не о нем."""
        with self.factory() as db:
            done = db.execute(update(DzenRepoFeed).where(
                DzenRepoFeed.client_id == self.client_id, DzenRepoFeed.status == self.row.status,
                DzenRepoFeed.consent_at.is_not_distinct_from(self.row.consent_at))
                .values(next_at=self.at + wait, updated_at=now(), **values)).rowcount
            db.commit()
        if done:
            self.row = replace(self.row, **values)
        return bool(done)

    def stop(self, reason: str) -> None:
        """Дальше по новому разрешению. Измененный или удаленный файл больше не наш."""
        lost = {"base_blob": None} if reason in (CHANGED, REMOVED) else {}
        self.save(DAY, status=STOPPED, reason=reason, mark=None, pr_number=None, next_blob=None, **lost)

    def _foreign(self, there: str) -> None:
        """В основной ветке не тот файл, который записали мы."""
        self.stop(TAKEN if self.row.base_blob is None else REMOVED if there == ABSENT else CHANGED)

    def _pause(self, db: Session) -> str | None:
        """Почему сейчас не пишем. Спрашиваем в начале и последним чтением перед слиянием."""
        row = db.get(DzenRepoFeed, self.client_id, populate_existing=True)
        if row is None or row.consent_at != self.row.consent_at:
            return "off"
        if client_seat.suspended(db, self.client_id, row.consent_by):
            return "person_disabled"  # аккаунт клиента отключен: разрешение ждет его, а не стирается
        if not _allows(db, row):
            return "off"
        if db.scalar(select(Client.dzen_url).where(Client.id == self.client_id)) is None:
            return "no_channel"
        where = place(db, self.client_id)
        if where is None:
            return "no_access"
        if not _same(row, where):
            return "off"
        self.where = where
        return page_edit._stopped(db, self.client_id)

    def allowed(self) -> bool:
        with self.factory() as db:
            return self._pause(db) is None

    def run(self) -> None:
        with self.factory() as db:
            row = db.get(DzenRepoFeed, self.client_id)
            if row is None:
                return
            self.row = _Row(**{f: getattr(row, f) for f in _Row.__dataclass_fields__})
            if row.status == OFF:
                access = repo_access.get(db, self.client_id)
                same = access is not None and (access.repo or "").lower() == self.row.repo.lower()
                held = page_edit._stopped(db, self.client_id) is not None
                db.rollback()
                self._withdraw(same, held)
                return
            why = self._pause(db)
            if why == "off":  # другой владелец проекта, новый текст или другой репозиторий: прежнее не действует
                # строку клиента первой, как удаление и смена репозитория: иначе журнал взял бы ее после ленты
                db.execute(select(Client.id).where(Client.id == self.client_id)
                           .with_for_update(read=True, key_share=True))
                forbid(db, self.client_id, None)
                db.commit()
                return
            data = build(db, self.client_id, self.where, empty=self.row.base_blob is not None) if why is None else b""
        if why is not None:
            self.save(IDLE)
            return
        try:
            self._move(data)
        except page_edit.Refused as e:
            self.save(IDLE if e.status >= 500 else HOUR)
        except PageRepoError as e:
            again = e.transient or e.code == "stale"
            self.save(IDLE if again else DAY, **({} if again else {"reason": GITHUB}))

    def _move(self, data: bytes) -> None:
        blob, base = blob_sha(data) if data else ABSENT, self.row.base_blob
        if self.row.mark is None:
            if not data:
                self.save(IDLE, reason=NO_ARTICLES)
                return
            if blob == base or self.row.merged_at is not None and self.at < self.row.merged_at + EVERY:
                if self.row.seen_at is None or self.row.seen_at + DAY <= self.at:  # на месте ли
                    there = self._with_repo(lambda repo: repo.look(self.where.path)[0])
                    if there != base:
                        self._foreign(there)
                        return
                    self.row = replace(self.row, seen_at=self.at)
                self._live()
                return
        self._with_repo(lambda repo: self._write(repo, data, blob))

    def _with_repo(self, work):
        with self.factory() as db:
            repo = page_edit._open(db, self.client_id, self.deps, write=True)[0]
        try:
            return work(repo)
        finally:
            repo.close()

    def _write(self, repo, data: bytes, blob: str) -> None:
        if self.row.pr_number is not None or self._open(repo, data, blob):
            self._follow(repo, data, blob)

    def _open(self, repo, data: bytes, blob: str) -> bool:
        """Открыть запрос с файлом. False: дальше в этот проход делать нечего."""
        path, base = self.where.path, self.row.base_blob
        if self.row.mark is not None:  # прошлый проход оборвался: запрос мог появиться
            found = repo.find(self.row.mark, path)
            if found is not None:
                return self.save(SOON, pr_number=found[0])
            if not data:
                self.save(IDLE, status=ON, mark=None, next_blob=None)
                return False
        there, folder = repo.look(path)
        if there != (base or ABSENT):
            self._foreign(there)
            return False
        if base is None:
            if not folder:
                self.stop(NO_FOLDER)
                return False
            state = self.deps.reader(self.where.feed)["state"]  # ленту может собирать сам сайт
            if state != dzen_feed.NOT_FOUND:
                if state == dzen_feed.NO_DATA:
                    self.save(HOUR, reason=SILENT)
                elif self.row.consent_at is not None and self.at < self.row.consent_at + DAY:
                    self.save(HOUR, reason=TAKEN)  # прежний файл убрали, а сайт еще не собрался: сутки ждем
                else:
                    self.stop(TAKEN)
                return False
        mark = self.row.mark if self.row.mark is not None and self.row.next_blob == blob else uuid.uuid4().hex
        if not self.allowed() or not self.save(SOON, status=OPEN, reason=None, mark=mark, next_blob=blob):
            return False
        number, _ = repo.propose(mark=mark, path=path, before_blob=base or ABSENT, data=data, title=TITLE,
                                 body=BODY % path)
        return self.save(SOON, pr_number=number)

    def _follow(self, repo, data: bytes, blob: str) -> None:
        mark, number, path = self.row.mark, self.row.pr_number, self.where.path
        state = repo.pull(number, mark, path).state
        if state == "closed":
            self.stop(CLOSED)
            return
        if state == "open" and blob != self.row.next_blob:  # пока запрос ждал, статья вышла или снята
            if not self.allowed():
                self.save(SOON)
                return
            if not data:  # сняли все: первый файл уже не нужен
                repo.withdraw(number, mark)
                self.save(IDLE, status=ON, reason=NO_ARTICLES, mark=None, pr_number=None, next_blob=None)
                return
            if repo.refresh(mark=mark, path=path, before_blob=self.row.next_blob, data=data, title=TITLE):
                state = repo.pull(number, mark, path).state  # слили раньше нас: в основной ветке прежний состав
                if state == "open" and not self.save(SOON, next_blob=blob):
                    return
        if state == "open":
            result = repo.merge_edit(number, mark=mark, path=path, before_blob=self.row.base_blob or ABSENT,
                                     after_blob=self.row.next_blob, title=TITLE, allowed=self.allowed)
            if not result.merged and result.code == "base_changed":
                there = repo.look(path)[0]
                repo.withdraw(number, mark)  # уже слитый это не трогает
                if there != self.row.next_blob:  # пока запрос ждал, файл появился или его поправили: наш не нужен
                    self._foreign(there)
                    return
            elif not result.merged:
                if result.code in ("pending", "sha_changed", "not_open", "not_allowed"):
                    self.save(SOON)
                elif result.code == "refused" and self.row.reason not in (CHECKS, OWNER_MERGES):
                    self.save(IDLE, reason=CHECKS)
                else:  # защита ветки, проверки, чужой коммит, нет права: сливает владелец
                    self.save(HOUR, reason=OWNER_MERGES)
                return
        with self.factory() as db:
            _audit(db, self.client_id, None, "merged", number=number)
            db.commit()
        self.save(SOON, status=ON, reason=None, **self._merged())

    def _merged(self) -> dict:
        """Наш файл в основной ветке."""
        return {"base_blob": self.row.next_blob, "merged_at": self.at, "seen_at": self.at, "mark": None,
                "pr_number": None, "next_blob": None}

    def _live(self) -> None:
        """Файл в основной ветке. Собрался ли с ним сайт, видно только на самом сайте."""
        seen = {"seen_at": self.row.seen_at}
        if self.row.live_at is not None:
            self.save(IDLE, reason=None, **seen)
            return
        if self.deps.reader(self.where.feed)["state"] == dzen_feed.OK:
            self.save(IDLE, reason=None, live_at=self.at, **seen)
            return
        late = self.row.merged_at is not None and self.row.merged_at + LIVE_WAIT <= self.at
        told = self.row.told_at
        if late and told is None and self.deps.notify(_not_live(self.where.host)):
            told = self.at
        self.save(EVERY if late else IDLE, reason=NOT_LIVE if late else None, told_at=told, **seen)

    def _withdraw(self, same: bool, held: bool) -> None:
        """Разрешение сняли, а запрос остался: закрываем свой. Владелец успел его принять: файл наш, это запоминаем.
        Подключен другой репозиторий или никакой: закрыть нечем, а в новый с прежним номером не ходим."""
        done: dict = {"mark": None, "pr_number": None, "next_blob": None}
        if not same or held:
            self.save(HOUR, **({} if same else done))
            return

        def close(repo) -> str:
            mark, number, path = self.row.mark, self.row.pr_number, self.row.path
            state = ""
            if number is None:
                number, state = repo.find(mark, path) or (None, "")
            if number is not None:
                state = repo.pull(number, mark, path).state
                if state == "open":
                    repo.withdraw(number, mark)
            return state

        try:
            if self._with_repo(close) == "merged":
                done = self._merged()
        except page_edit.Refused:  # доступа сейчас нет: закроем, когда вернется
            self.save(HOUR)
            return
        except PageRepoError as e:
            self.save(IDLE if e.transient else DAY)  # метку не теряем: иначе запрос остался бы открытым без разрешения
            return
        self.save(DAY, **done)


def _not_live(host: str) -> tg_format.Alert:
    plain = "Echo AI: лента Дзена на сайте %s не появилась за двое суток после слияния. Проверьте сборку сайта." % host
    return tg_format.card(plain, "Лента Дзена не появилась на сайте", [
        ["Сайт", host], ["Сколько", "двое суток после слияния"], ["Что сделать", "проверить сборку сайта"]])


def sweep_once(factory=None, at: datetime | None = None, deps=None) -> int:
    """Один проход. Возвращает, сколько проектов прошли без сбоя."""
    factory, at, deps = factory or session_factory(), at or now(), deps or Deps()
    with factory() as db:
        clients = due(db, at)
    failed, last = 0, ""
    for client_id in clients:
        step = _Step(factory, client_id, at, deps)
        try:
            step.run()
        except Exception:  # noqa: BLE001 - сбой одного клиента не останавливает остальных
            failed, last = failed + 1, type(sys.exc_info()[1]).__name__
            log.warning("Лента Дзена в репозитории: проход не выполнен (%s)", last)
            if hasattr(step, "row"):
                step.save(HOUR)
    if failed and failed == len(clients):
        raise job_health.AllFailed(last)
    return len(clients) - failed
