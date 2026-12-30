"""Статьи в кабинете клиента: /api/articles (список, карточка, решение). Формы ответов совпадают с типами
ArticleSummary, ArticleDetail и ArticleDecision в web/src/api/types.ts.

Клиент берется из сессии, не из запроса: чужая статья отвечает так же, как несуществующая (404). Читают все участники
клиента, решение принимает только владелец. Данных, которых нет в базе, не выдумываем: пустая дата публикации = null."""
import logging
import re
import uuid
from dataclasses import replace
from html.parser import HTMLParser
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, StrictBool, StrictStr
from sqlalchemy import select
from sqlalchemy.orm import Session, defer

from echo_api import (
    ai_gateway,
    alerts,
    auth_service,
    client_progress,
    client_seat,
    dzen_setup,
    page_watch_gate,
    release_stop,
    repo_access,
    service_activation,
    service_package,
    service_topics,
    work_access,
)
from echo_api.api_routes import Current, current, decider, owner
from echo_api.database import get_db
from echo_api.db_locks import person_first
from echo_api.models import Article, ArticleMedia, Client, Publication, Site, now
from echo_api.publishing import (
    channel_marks,
    content,
    crosspost,
    page_call,
    pictures,
    post_calls,
    rewrite,
    rewrite_site,
    service_publication,
)
from echo_api.publishing.base import waits_page
from echo_api.publishing.live import site_target
from echo_api.publishing.media import NAME_RE
from echo_api.publishing.media import SCHEME as MEDIA_SCHEME
from echo_api.telegram_publisher import OK, REJECTED, UNKNOWN_REPLY

router = APIRouter(prefix="/api/articles")
log = logging.getLogger("echo_api.articles")

MAX_COMMENT = 2000
_SPACES = re.compile(r"[\x00-\x20\x7f]")
UNSAFE_SCHEMES = ("javascript:", "data:", "vbscript:")  # такие ссылки в карточке помечаются явно (#184: запрет в CI)
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")  # как в брифе (brief.py): без управляющих символов


def _error(code: str, status: int) -> JSONResponse:
    return JSONResponse({"error": code}, status_code=status)


def _int(value) -> int:
    try:
        n = int(value)
    except (TypeError, ValueError):
        return 0
    return n if 0 < n <= 4000 else 0


class _Blocks(HTMLParser):
    """HTML статьи в блоки h2, h3, p, ul без разметки. Прочие теги дают текст абзаца, скрипты и стили отбрасываются.

    Вложенные списки и абзацы внутри пунктов сводятся в один плоский список верхнего уровня в порядке чтения:
    текст не теряется (клиент согласует версию целиком)."""

    BLOCK_TAGS = ("h1", "h2", "h3", "h4", "p", "li", "blockquote")

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.blocks: list[dict] = []
        self._kind: str | None = None
        self._buf: list[str] = []
        self._list: list[str] | None = None
        self._depth = 0  # глубина вложенности ul и ol
        self._skip = 0
        self._table: list[list[str]] | None = None  # строки текущей таблицы (вложенные таблицы идут в ту же)
        self._header = False
        self._href: str | None = None
        self._href_at = 0  # позиция буфера в начале ссылки: адрес сверяем только с текстом самой ссылки

    def _flush(self):
        text = " ".join("".join(self._buf).split())
        self._buf = []
        kind, self._kind = self._kind, None
        if kind == "cell" and self._table:  # пустую ячейку сохраняем: иначе столбцы поедут
            self._table[-1].append(text)
            return
        if not text:
            return
        if self._depth > 0 and self._list is not None:
            self._list.append(text)  # любой текст внутри списка, в том числе после вложенного, остается пунктом
        else:
            self.blocks.append({"type": "p" if kind in (None, "li") else kind, "text": text})

    def handle_starttag(self, tag, attrs):
        if self._table is not None and self._kind == "cell" and tag in self.BLOCK_TAGS + ("ul", "ol", "br"):
            self._buf.append(" ")  # абзацы, списки и переносы внутри ячейки остаются текстом ячейки
            return
        if tag in ("script", "style"):
            self._skip += 1
        elif tag in self.BLOCK_TAGS:
            self._flush()
            self._kind = {"h1": "h2", "h2": "h2", "h3": "h3", "h4": "h3", "li": "li"}.get(tag, "p")
        elif tag in ("ul", "ol"):
            self._flush()
            if self._depth == 0:
                self._list = []
            self._depth += 1
        elif tag == "table":
            self._flush()
            if self._table is None:
                self._table, self._header = [], False
        elif tag == "tr" and self._table is not None:
            self._flush()
            self._table.append([])
        elif tag in ("td", "th") and self._table is not None:
            self._flush()
            if not self._table:
                self._table.append([])
            self._header = self._header or (tag == "th" and len(self._table) == 1)
            self._kind = "cell"
        elif tag == "a":
            href = " ".join((dict(attrs).get("href") or "").split())  # браузер обрезает пробелы и переводы строк
            self._href = href if href and not href.startswith("#") else None  # якорь внутри страницы не показываем
            self._href_at = len(self._buf)
        elif tag == "img":
            data = dict(attrs)
            alt = " ".join((data.get("alt") or "").split())
            src = data.get("src") or ""
            if src.startswith(MEDIA_SCHEME) and self._table is None and self._depth == 0 and not self._skip:
                # картинка статьи из нашей базы (Issue #806): отдельный блок; адрес файла в карточку добавляет _detail
                self._flush()
                self.blocks.append({"type": "image", "name": src[len(MEDIA_SCHEME):][:70], "alt": alt,
                                    "width": _int(data.get("width")), "height": _int(data.get("height"))})
            else:
                # статья, импортированная до решения 806, может ссылаться на картинку с чужого хоста: ее содержимое
                # можно сменить после согласования, поэтому адрес виден в карточке (Issue #620, A10-03). Новый импорт
                # такие картинки не принимает
                where = "" if src.startswith(MEDIA_SCHEME) else _SPACES.sub("", src)[:200]
                where = f", адрес {where}" if where else ""
                self._buf.append(f" [изображение: {alt}{where}] " if alt else f" [изображение без описания{where}] ")
        elif tag == "br":
            self._buf.append(" ")

    def handle_endtag(self, tag):
        if self._table is not None and self._kind == "cell" and tag in self.BLOCK_TAGS + ("ul", "ol"):
            self._buf.append(" ")
            return
        if tag in ("script", "style"):
            self._skip = max(0, self._skip - 1)
        elif tag in self.BLOCK_TAGS:
            self._flush()
        elif tag in ("td", "th", "tr") and self._table is not None:
            self._flush()
        elif tag == "table" and self._table is not None:
            self._flush()
            rows = [r for r in self._table if any(r)]
            if rows:
                self.blocks.append({"type": "table", "header": self._header, "rows": rows})
            self._table = None
        elif tag == "a":
            href, self._href = self._href, None
            link_text = " ".join("".join(self._buf[self._href_at:]).split())
            # адрес рядом с текстом: клиент видит, куда ведет любая ссылка (в том числе mailto, tel, //сайт);
            # скрываем его только когда текст ссылки совпадает с адресом целиком (без учета регистра и хвостового «/»),
            # иначе «https://evil.ru.gosuslugi.ru» мог бы прикрыть ссылку на evil.ru
            if href and link_text.rstrip("/").lower() != href.rstrip("/").lower():
                # браузер выкидывает табуляции, переводы строк и пробелы внутри схемы: «java\tscript:» это javascript:
                squeezed = _SPACES.sub("", href)
                unsafe = squeezed.lower().startswith(UNSAFE_SCHEMES)
                self._buf.append(f" (небезопасная ссылка: {squeezed[:200]})" if unsafe else f" ({href[:500]})")
        elif tag in ("ul", "ol") and self._depth > 0:
            self._flush()
            self._depth -= 1
            if self._depth == 0:
                if self._list:
                    self.blocks.append({"type": "ul", "text": self._list})
                self._list = None

    def handle_data(self, data):
        if self._skip:
            return
        if self._kind is None:
            self._kind = "li" if self._depth > 0 else "p"
        self._buf.append(data)

    def close(self):
        super().close()
        self._flush()
        if self._table:  # таблица не закрыта в HTML: строки все равно показываем
            rows = [r for r in self._table if any(r)]
            if rows:
                self.blocks.append({"type": "table", "header": self._header, "rows": rows})
            self._table = None
        if self._depth > 0 and self._list:  # список не закрыт в HTML: текст все равно показываем
            self.blocks.append({"type": "ul", "text": self._list})
            self._list, self._depth = None, 0


def blocks_of(html: str) -> list[dict]:
    parser = _Blocks()
    parser.feed(html)
    parser.close()
    return parser.blocks


def _is_tilda(site: Publication) -> bool:
    return (site.target or "").startswith("tilda:")


def _status(art: Article, site: Publication | None) -> str:
    """Статус для клиента из статуса статьи и строки публикации на сайт.

    draft в базе не бывает (статья появляется уже на согласовании). unknown (результат публикации не подтвержден)
    показываем как failed: клиенту нужно внимание команды, а не обещание «вышло». Снятая статья (`withdrawn_at`:
    в main у нее `status: draft` или ее файла больше нет, Issue #619) показывается как withdrawn: решить по ней нельзя,
    пока ее не вернет новый импорт."""
    if art.withdrawn_at is not None:
        return "withdrawn"
    # отправка начата, а согласование потеряно вместе с базой (сверка после восстановления): решать уже поздно
    if art.status != "approved" and not (art.status == "in_review" and content._started(site)):
        return art.status
    if site is None:
        return "approved"
    if site.status == "published":
        return "published"
    if site.status in ("failed", "unknown"):
        return "failed"
    if site.status == "awaiting":  # PR в репозитории сайта открыт или слит, страницы еще нет (решение 131)
        if waits_page(site.target):  # Тильда (Issue #807) или блог на поддомене (Issue #620): страница не подтверждена
            return "awaiting_page"
        return "awaiting_merge"
    if site.status == "publishing" or art.publish_after is not None:
        return "scheduled"
    return "approved"


# Причины строки awaiting, по которым состояние PR известно точно. Остальные (pr_open_7d: после слияния публикатор
# при needs_human оставляет прежнюю причину; restore_awaiting, awaiting_no_access, follow_failing: …) состояния PR
# не говорят: merged null, «неизвестно».
_PR_MERGED = frozenset({"merged_waiting_live", "merged_held", "merged_held_48h", "merged_not_live_48h",
                        "pr_files_foreign", "auto_merged"})
# автослияние (Issue #755): ждем окна, GitHub отказал, владелец правил PR, у ветки правила, статью сняли или изменили
# в main: PR открыт. auto_merge_failed (needs_human)
# как pr_open_7d: после ручного слияния причина остается прежней, поэтому «неизвестно»
_PR_OPEN = frozenset({"awaiting_merge", "auto_merge_wait", "auto_merge_refused", "auto_merge_edited",
                      "auto_merge_protected", "auto_merge_stopped", "price_changed_pr", page_watch_gate.HOLD_REASON})


def _pr_merged(reason: str | None) -> bool | None:
    if reason in _PR_MERGED:
        return True
    return False if reason in _PR_OPEN else None


def _site_state(site: Publication | None, repo: str | None) -> dict | None:
    """Что клиенту сказать о строке сайта канала «репозиторий сайта» (решение 131, SITE-REPO.md, раздел 5).

    awaiting: PR открыт (`merged` false) или слит и ждем выкладку сайта (`merged` true); `pr_url` только пока у нас
    есть доступ к тому же репозиторию, где открыт PR (после отключения или смены репозитория: null). `held`: PR
    держит запрет новых статей (решение 1344), сливаем его мы, от клиента ничего не нужно.
    published_note: статья вышла не согласованной версией (`owner_edited`: правка владельца сайта в PR,
    `version_unchecked`: версию нечем сравнить). Остальным строкам null."""
    if site is None:
        return None
    if site.status == "awaiting" and waits_page(site.target):
        # страница не подтверждена: wait (проверяем) или mismatch (страница есть, а заголовок или начало текста не те);
        # needs_human: ждем решения команды (Тильда 6 часов без страницы, блог на поддомене 48 часов или блог выключен)
        reason = site.last_reason or ""
        return {"kind": "awaiting_page", "place": "tilda" if _is_tilda(site) else "blog",
                "mismatch": reason in ("tilda_page_mismatch", "blog_page_mismatch", "blog_mismatch_48h"),
                "stuck": bool(site.needs_human)}
    if site.status == "awaiting":
        number = site.external_id if (site.external_id or "").isdigit() else None
        # номер PR относится к репозиторию из target строки, а не к нынешнему: после смены репозитория ссылки нет
        same = bool(repo) and (site.target or "").startswith("repo:github:%s/" % repo.lower())
        url = "https://github.com/%s/pull/%s" % (repo, number) if same and number else None
        return {"kind": "awaiting", "merged": _pr_merged(site.last_reason), "pr_url": url,
                "held": site.last_reason == page_watch_gate.HOLD_REASON}
    if site.status == "published" and site.last_reason in ("owner_edited", "version_unchecked"):
        return {"kind": "published_note", "note": site.last_reason}
    return None


def _summary(art: Article, site: Publication | None, target: dict | None = None, repo: str | None = None,
             automatic: bool = False, waits_numbers: bool = False, stopped: str | None = None) -> dict:
    published = site is not None and site.status == "published" and site.published_at is not None
    when = site.published_at if published else art.publish_after
    status = _status(art, site)
    manual = site is not None and site.mode == "manual"
    return {
        "id": str(art.id),
        "slug": art.slug,
        "title": art.title,
        "status": status,
        "publish_at": when.isoformat() if when else None,
        "updated_at": art.updated_at.isoformat(),
        # Есть ли куда выйти: только у утвержденной и запланированной статьи, у остальных площадка не важна (Issue #574)
        # Ручная строка сайта (mode manual): автоматика ее не берет, «выдайте доступ» было бы ложью, поэтому null
        "publish_target": None if manual or not (automatic or status in ("approved", "scheduled")) else target,
        "site_state": _site_state(site, repo),
        # выйдет без решения клиента (решение 1277): режим включен, а по версии еще не было решений и правок
        "auto_accept": automatic,
        # дата наступила, но перед первой статьей ждем числа сайта для исходного среза (решение 1313)
        "waits_numbers": waits_numbers,
        # почему готовая статья сейчас не выйдет сама в назначенный день (release_stop); остальным null
        "stopped": stopped if (automatic or art.status == "approved") and art.withdrawn_at is None
        and release_stop.concerns(site) else None,
    }


def _media_blocks(art: Article, cover: ArticleMedia | None) -> tuple[list[dict], dict | None]:
    """Блоки карточки с картинками статьи и обложка. Адреса файлов не отдаем: кабинет берет их запросом
    `GET /api/articles/{id}/media/{имя}` с выбранным проектом (заголовок вкладки)."""
    blocks = blocks_of(art.html)
    for b in blocks:
        if b["type"] == "image" and not NAME_RE.fullmatch(b["name"]):
            b["type"], b["text"] = "p", "[изображение без описания]"  # имя не нашего вида: файл не запрашивается
    cover_json = {"name": cover.name, "alt": cover.alt, "width": cover.width, "height": cover.height} if cover else None
    return blocks, cover_json


def _detail(art: Article, site: Publication | None, target: dict | None = None, repo: str | None = None,
            cover: ArticleMedia | None = None, automatic: bool = False, topic: str | None = None,
            waits_numbers: bool = False, stopped: str | None = None) -> dict:
    status = _status(art, site)
    blocks, cover_json = _media_blocks(art, cover)
    return {
        **_summary(art, site, target, repo, automatic, waits_numbers, stopped),
        "meta_description": art.meta_description,  # пусто = нет данных (фронтенд показывает «нет данных»)
        "blocks": blocks,
        "cover": cover_json,
        "client_comment": art.client_comment if status in ("revision_requested", "rejected") else None,
        "sensitive": status == "in_review" and topic not in (None, "нет"),  # медицина, право, финансы: ждет клиента
        "topic_unmarked": status == "in_review" and topic is None,  # категория не записана: не значит «нет»
        "content_sha256": art.content_sha256,  # версия, которую видит клиент; в решении можно вернуть для сверки
    }


def _site_pub(db: Session, article_id) -> Publication | None:
    return db.scalar(select(Publication).where(Publication.article_id == article_id, Publication.channel == "site"))


def _cover(db: Session, art: Article) -> ArticleMedia | None:
    return db.scalar(select(ArticleMedia).options(defer(ArticleMedia.data)).where(
        ArticleMedia.article_id == art.id, ArticleMedia.client_id == art.client_id, ArticleMedia.role == "cover"))


def _automatic(db: Session, art: Article) -> bool:
    return art.status == "in_review" and art.id in service_publication.automatic_ids(db, art.client_id, now())


def _repo_name(db: Session, client_id) -> str | None:
    """Репозиторий сайта клиента для ссылки на PR: только пока доступ не отключен."""
    row = repo_access.get(db, client_id)
    return row.repo if row is not None and row.status != "revoked" else None


def _wait_numbers_ids(db: Session, client: Client, rows, auto: set) -> set:
    """Статьи из `rows` (статья, строка сайта), которые держит только ожидание чисел перед первой публикацией."""
    t = now()
    held = {a.id for a, p in rows if a.withdrawn_at is None and (a.status == "approved" or a.id in auto)
            and client_progress.held_by_numbers(p, a.publish_after, t)}
    return held if held and client_progress.numbers_wait(db, client, t) else set()


def _stopped_index(db: Session, client: Client, stopped: str | None) -> dict:
    return {"stopped_index": release_stop.index_detail(db, client, now())} if stopped == "index" else {}


def _to_dzen(db: Session, client: Client, art: Article, site) -> bool:
    """Дзен возьмет статью лентой, когда она выйдет: то же правило, что у меток (channel_marks). Берет ли он страницы
    под отрасли и страницы услуг, зависит от сайта (dzen_setup.takes)."""
    waits = site is None or site.status == "pending" and not site.maybe_posted and not site.restore_check
    return waits and art.withdrawn_at is None and art.status in ("in_review", "approved") \
        and dzen_setup.takes(db, client)[bool(art.segment) or service_topics.is_page(db, art)]


def _card(db: Session, cur: Current, art: Article) -> dict:
    cid = cur.client.id
    site, automatic = _site_pub(db, art.id), _automatic(db, art)
    waits = bool(_wait_numbers_ids(db, cur.client, [(art, site)], {art.id} if automatic else set()))
    card = _detail(art, site, site_target(db, cid), _repo_name(db, cid), _cover(db, art),
                   automatic, service_publication.topic(db, art), waits, release_stop.reason(db, cur.client, now()))
    draft = rewrite_site.card(db, art, now())
    if draft is not None and draft["offer"] is not None:
        before = draft["offer"].pop("before")
        draft["offer"] = {"title": rewrite_site.split(before)[0],
                          "blocks": blocks_of(rewrite_site.page(db, art, before))}
    return {**card, **_stopped_index(db, cur.client, card["stopped"]),
            "site_draft": draft,
            "site_calls": page_call.view(db, art, site),
            "site_picture": pictures.site_card(db, art, now()),
            "to_dzen": _to_dzen(db, cur.client, art, site),
            "announcements": pictures.attach(db, art, rewrite.attach(
                db, art, crosspost.for_article(db, art, now()), now()), now()),
            "picture_templates": pictures.templates(db, cid)}


def _article(db: Session, client_id, raw_id: str) -> Article | None:
    try:
        aid = uuid.UUID(raw_id)
    except ValueError:
        return None
    return db.scalar(select(Article).where(Article.id == aid, Article.client_id == client_id))


@router.get("")
def list_articles(cur: Current = Depends(current), db: Session = Depends(get_db)):
    rows = db.execute(
        select(Article, Publication).options(defer(Article.html), defer(Article.body_md))  # списку тексты не нужны
        .outerjoin(Publication, (Publication.article_id == Article.id) & (Publication.channel == "site"))
        .where(Article.client_id == cur.client.id)
        .order_by(Article.updated_at.desc(), Article.id)
    ).all()
    repo = _repo_name(db, cur.client.id) if any(p is not None and p.status == "awaiting" for _, p in rows) else None
    auto = (service_publication.automatic_ids(db, cur.client.id, now())
            if any(a.status == "in_review" for a, _ in rows) else set())
    # один раз на клиента, и только если есть статья, которой предстоит выйти
    target = site_target(db, cur.client.id) if auto or any(a.status == "approved" for a, _ in rows) else None
    waits = _wait_numbers_ids(db, cur.client, rows, auto)
    stopped = release_stop.reason(db, cur.client, now()) if target is not None else None
    out = [(_summary(a, p, target, repo, a.id in auto, a.id in waits, stopped), a.id) for a, p in rows]
    marks = channel_marks.of(db, cur.client.id, [i for card, i in out if card["status"] != "published"], auto, now())
    return [{**card, "channels": marks.get(i, [])} for card, i in out]


def _auto_accept(db: Session, client_id) -> dict:
    """turned_off: режим выключен явно, без клиента статьи не выйдут. can_enable: включить можно в самом кабинете.
    Все false: не хватает условий или решает сотрудник, сейчас статьи согласует клиент."""
    row = db.get(service_activation.ServiceActivation, client_id, populate_existing=True)
    return {"enabled": service_publication.releases(db, client_id, now()),
            "turned_off": row is not None and not row.enabled,
            "can_enable": service_publication.client_can_enable(db, client_id, now())}


@router.get("/auto-accept")
def get_auto_accept(cur: Current = Depends(current), db: Session = Depends(get_db)):
    """Принимаются ли статьи проекта автоматически (решение 1277) и что сейчас не дает им выходить (release_stop)."""
    stopped = release_stop.reason(db, cur.client, now())
    return {**_auto_accept(db, cur.client.id), "stopped": stopped,
            **_stopped_index(db, cur.client, stopped)}


class AutoAccept(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: StrictBool


@router.put("/auto-accept")
def put_auto_accept(body: AutoAccept, cur: Current = Depends(decider), db: Session = Depends(get_db)):
    """Тот, кто согласует статьи (client_seat), берет их на себя или отдает системе. Выключенное сотрудником включит
    только клиент, вошедший в кабинет сотрудника. Уже начатую отправку выключение не отменяет."""
    # строка человека первой: журнал ссылается на нее, порядок общий (db_locks). Только KEY SHARE: решение по статье
    # держит блокировку клиента и тоже пишет журнал с этим человеком
    person_first(db, cur.user.id)
    content.lock_client(db, cur.client.id)
    db.scalar(select(Client.id).where(Client.id == cur.client.id).with_for_update())
    decider(cur, db)  # пока ждали строку, клиент мог войти или ему закрыли вход (client_seat)
    state = _auto_accept(db, cur.client.id)
    if body.enabled and not state["enabled"] and not state["can_enable"]:
        return _error("auto_accept_unavailable", 409)
    if not state["enabled" if body.enabled else "turned_off"]:
        # выключение сохраняем и тогда, когда режим еще ждет оплаты: иначе он включился бы вопреки ответу клиента
        site = db.scalar(select(Site).where(Site.client_id == cur.client.id))
        pkg = service_package.open_package(db, cur.client.id)
        if site is None or pkg is None:
            return _error("auto_accept_unavailable", 409)
        service_activation.save(db, cur.user, cur.client.id, site, pkg, body.enabled, by_client=True)
        if not body.enabled:
            service_publication.return_unsent(db, cur.client.id, now())
        db.commit()
    return _auto_accept(db, cur.client.id)


@router.get("/{article_id}")
def get_article(article_id: str, cur: Current = Depends(current), db: Session = Depends(get_db)):
    art = _article(db, cur.client.id, article_id)
    if art is None:
        return _error("not_found", 404)
    return _card(db, cur, art)


@router.get("/{article_id}/media/{name}")
def get_media(article_id: str, name: str, cur: Current = Depends(current), db: Session = Depends(get_db)):
    """Файл картинки версии статьи для карточки (Issue #806). Только участники клиента статьи: чужая статья и чужое
    имя это 404, как у карточки. Файл отдается как картинка, без угадывания типа и без исполнения (имя и тип
    проверены при импорте)."""
    art = _article(db, cur.client.id, article_id)
    if art is None or not NAME_RE.fullmatch(name):
        return _error("not_found", 404)
    row = db.scalar(select(ArticleMedia).where(
        ArticleMedia.article_id == art.id, ArticleMedia.client_id == cur.client.id, ArticleMedia.name == name)
        .order_by(ArticleMedia.role).limit(1))
    if row is None:
        return _error("not_found", 404)
    return _image(bytes(row.data), row.mime)


def _image(data: bytes | None, mime: str) -> Response:
    if data is None:
        return _error("not_found", 404)
    return Response(data, media_type=mime, headers={
        "X-Content-Type-Options": "nosniff", "Content-Security-Policy": "default-src 'none'; sandbox",
        "Content-Disposition": "inline"})


class Decision(BaseModel):
    decision: Literal["approve", "request_revision", "reject"]
    comment: StrictStr | None = None
    content_sha256: StrictStr | None = None  # версия, которую видел клиент (карточка отдает ее же); обязательна


@router.post("/{article_id}/decision")
def decide(article_id: str, body: Decision, cur: Current = Depends(decider), db: Session = Depends(get_db)):
    """Согласовать, попросить правки или отклонить. Ответ: карточка статьи. Решает клиент, а до его входа сотрудник."""
    if not body.content_sha256:
        return _error("version_required", 400)  # решение только по версии, которую клиент видел
    comment = (body.comment or "").strip()
    try:
        comment.encode("utf-8")  # одиночный суррогат (\ud800): psycopg дал бы 500, как в brief.py
    except UnicodeEncodeError:
        return _error("invalid_comment", 400)
    if _CONTROL.search(comment):
        return _error("invalid_comment", 400)  # NUL PostgreSQL не хранит (был бы 500); прочие управляющие как в брифе
    if body.decision != "approve" and not comment:
        return _error("comment_required", 400)
    if len(comment) > MAX_COMMENT:
        return _error("comment_too_long", 400)
    person_first(db, cur.user.id)
    if body.decision == "approve" and work_access.enforcing():
        # После ожидания импорта или публикации заново читаем версию статьи и остаток пакета.
        content.lock_client(db, cur.client.id)
        # Пауза, отключение сайта, удаление, смена и снятие тарифа блокируют строку клиента, отмена оплаты ждет строку
        # платежа (work_access). SHARE удерживает допуск до commit. Без платного режима допуск не проверяется вовсе.
        if db.scalar(select(Client.id).where(Client.id == cur.client.id).with_for_update(read=True)) is None:
            return _error("not_found", 404)
    art = _article(db, cur.client.id, article_id)
    if art is None:
        return _error("not_found", 404)
    if body.content_sha256 != art.content_sha256:
        return _error("stale_version", 409)  # текст изменился, пока клиент читал: сначала открыть новую версию
    if art.withdrawn_at is not None:
        return _error("withdrawn", 409)  # статью сняли: решение возможно только после нового импорта (решение 84)
    moment = now()
    common = dict(user_id=cur.user.id, role="client", now=moment)
    if body.decision == "approve":
        if art.status == "approved" and art.approved_sha256 == art.content_sha256:
            done = True  # повтор нажатия: согласовано, ничего не меняем
        else:
            if not work_access.allows(db, cur.client.id, "approve"):
                return _error("work_unavailable", 409)
            done = content.approve_article(db, cur.client.id, art.id, body.content_sha256, **common)
    elif body.decision == "request_revision":
        done = content.request_revision(db, cur.client.id, art.id, comment, expected_sha256=body.content_sha256,
                                        **common)
    else:
        done = content.reject_article(db, cur.client.id, art.id, comment, expected_sha256=body.content_sha256,
                                      **common)
    if not done:
        db.rollback()
        db.refresh(art)
        if art.content_sha256 != body.content_sha256:  # импорт подменил текст между проверкой и записью
            return _error("stale_version", 409)
        if art.withdrawn_at is not None:  # статью сняли между проверкой и записью
            return _error("withdrawn", 409)
        return _error("not_decidable", 409)  # статья отклонена, публикуется или уже вышла
    db.commit()
    db.refresh(art)
    return _card(db, cur, art)


def post_eraser():
    """Бот платформы, который удаляет пост анонса. Тесты подменяют."""
    return alerts.cabinet_api()


@router.post("/{article_id}/announcements/{channel}/repost")
def repost_announcement(article_id: str, channel: str, cur: Current = Depends(owner), db: Session = Depends(get_db)):
    """Удалить вышедший пост анонса и поставить анонс в очередь заново, в нынешнем виде. Запрос к Telegram идет вне
    блокировки, намерение записано до него. Сбой после удаления: пост вернет повторное нажатие, уже удаленный пост
    отказом не считается."""
    art = _article(db, cur.client.id, article_id)
    if art is None or channel not in crosspost.CHANNELS:
        return _error("not_found", 404)
    api = post_eraser()
    if api is None:
        return _error("network", 503)
    person_first(db, cur.user.id)
    try:
        pub, body = crosspost.repost_body(db, art, channel, now())
    except crosspost.RepostError as e:
        db.rollback()
        return _error(e.code, 409)
    unsure = crosspost.repost_unsure(db, pub)  # прошлое удаление осталось без ответа: поста может уже не быть
    chat, message_id = pub.target, pub.external_id or ""  # пустым не бывает: проверено в repost_body
    crosspost.repost_mark(db, pub, crosspost.REPOST_STARTED, user_id=cur.user.id, now=now())
    db.commit()
    reply = api.call("deleteMessage", {"chat_id": chat, "message_id": int(message_id)})
    gone = reply.kind == REJECTED and "message to delete not found" in (reply.description or "").lower()
    if reply.kind != OK and not gone:
        if reply.kind != REJECTED:  # обрыв и 429 о посте ничего не говорят, поэтому отказ не пишем: повтор доделает
            unsure = unsure or (reply.sent and reply.kind == UNKNOWN_REPLY)
            return _error("repost_unsure" if unsure else "network", 503)
        person_first(db, cur.user.id)
        crosspost.repost_mark(db, pub, crosspost.REPOST_REFUSED, user_id=cur.user.id, now=now())
        db.commit()
        return _error("not_deletable", 409)
    person_first(db, cur.user.id)
    if not crosspost.requeue(db, art, channel, message_id, body, user_id=cur.user.id, now=now()):
        db.rollback()
        return _error("not_repostable", 409)  # второе нажатие: первое уже поставило анонс в очередь
    db.commit()
    db.refresh(art)
    return _card(db, cur, art)


def _may_edit(db: Session, user_id, client_id) -> bool:
    """Пост меняют ведущий сотрудник и клиент, который вошел в его кабинет (client_seat). Строки человека и клиента
    держим до конца транзакции."""
    return auth_service.lock_owner(db, user_id, client_id) or client_seat.may_consent(db, client_id, user_id)


def post_editor(cur: Current = Depends(current), db: Session = Depends(get_db)) -> Current:
    if cur.role != "owner" and not client_seat.decides(db, cur.user, cur.role, cur.client.id):
        raise HTTPException(403, "owner_only")
    return cur


class CallBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: StrictStr
    every: StrictBool = False
    by_rule: StrictBool = False  # убрать свой призыв поста, действует правило сети


@router.put("/{article_id}/announcements/{channel}/call")
def put_call(article_id: str, channel: str, body: CallBody, cur: Current = Depends(post_editor),
             db: Session = Depends(get_db)):
    """Призыв клиента в конце поста: этого или всех в этой сети (every). Пустой text убирает его."""
    _hold_owner(db, cur)
    art = _article(db, cur.client.id, article_id)
    if art is None or channel not in (*crosspost.CHANNELS, *page_call.PAGES):
        return _error("not_found", 404)
    try:
        done = crosspost.set_call(db, art, channel, body.text, body.every, user_id=cur.user.id, now=now(),
                                  by_rule=body.by_rule)
    except post_calls.CallError as e:
        db.rollback()
        return _error(e.code, 400)
    if not done:
        db.rollback()
        return _error("not_decidable", 409)
    db.commit()
    return _card(db, cur, art)


class RewriteBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ask: StrictStr


@router.post("/{article_id}/announcements/{channel}/ask-check")
def check_ask(article_id: str, channel: str, body: RewriteBody, cur: Current = Depends(post_editor),
              db: Session = Depends(get_db)):
    """Есть ли в просьбе реклама: {words, refused}. Бесплатно, в журнал и в нейросеть не идет."""
    art = _article(db, cur.client.id, article_id)
    if art is None or channel not in DRAFTS:
        return _error("not_found", 404)
    known = rewrite.known_text(art, rewrite.kind_of(channel).current(db, art, channel) or "")  # слова темы не реклама
    words, refused = rewrite.ask_ads(channel, body.ask[:rewrite.MAX_ASK], known)
    return {"words": words, "refused": refused}


def ai_chat():
    """Запрос к нейросети. Тесты подменяют: настоящий платный."""
    return ai_gateway.chat


def ai_price():
    """Цена модели по каталогу шлюза. Тесты подменяют."""
    return ai_gateway.price


def _draft_error(db: Session, e: rewrite.RewriteError) -> JSONResponse:
    db.rollback()
    return _error(e.code, e.status)


DRAFTS = (*crosspost.CHANNELS, rewrite_site.CHANNEL)  # что клиент переделывает: посты и текст статьи на сайте


@router.post("/{article_id}/announcements/{channel}/rewrite")
def rewrite_draft(article_id: str, channel: str, body: RewriteBody, cur: Current = Depends(post_editor),
                  db: Session = Depends(get_db), chat=Depends(ai_chat), price=Depends(ai_price)):
    """Переделать черновик поста по просьбе клиента (publishing/rewrite.py). Запрос платный: деньги заняты и записаны до
    него, сам запрос идет без открытой транзакции. Новая версия ждет «Утвердить»."""
    client_id, user_id = cur.client.id, cur.user.id
    if channel not in DRAFTS or _article(db, client_id, article_id) is None:
        return _error("not_found", 404)
    try:
        rewrite.clean_ask(body.ask)  # до обращения к шлюзу
        if not rewrite.available(db, client_id, now()):
            raise rewrite.RewriteError("rewrite_off")
        key = ai_gateway.open_key(db)
        db.commit()
        at = price(key)
        _hold_owner(db, cur)
        art = _article(db, client_id, article_id)
        if art is None:
            db.rollback()
            return _error("not_found", 404)
        job = rewrite.start(db, art, channel, body.ask, at, user_id=user_id, now=now())
        db.commit()
    except rewrite.RewriteError as e:
        return _draft_error(db, e)
    except ai_gateway.Unavailable as e:
        db.rollback()
        log.warning("переделка черновика недоступна: %s", e)
        return _error("rewrite_off", 503)
    got = rewrite.run(key, job, chat)
    if got.error == "access":
        ai_gateway.reject_key(db, key)
        db.commit()
    crosspost.lock_change(db, [client_id], user_id)
    art = _article(db, client_id, article_id)
    if art is None:
        db.rollback()
        return _error("not_found", 404)
    if not _may_edit(db, user_id, client_id):  # проект передали: расход пишем, текст не ставим
        got = replace(got, body=None, error="not_decidable")
    failed = rewrite.finish(db, art, job, got, user_id=user_id, now=now())
    db.commit()
    if failed is not None:
        return _error(failed if failed == "not_decidable" else "rewrite_" + failed, 409)
    return _card(db, cur, art)


def ai_picture():
    """Запрос картинки. Тесты подменяют: настоящий платный."""
    return ai_gateway.picture


def ai_picture_price():
    return ai_gateway.picture_price


class PictureAsk(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ask: StrictStr | None = None  # описание одной строкой: страница, открытая до выката промптов
    # промпт, который человек видит на экране: другой на сервере, значит 409 prompt_changed, деньги не тратим
    style: StrictStr = ""
    scene: StrictStr = ""


@router.post("/{article_id}/announcements/{channel}/picture")
def draw_picture(article_id: str, channel: str, body: PictureAsk, cur: Current = Depends(post_editor),
                 db: Session = Depends(get_db), draw=Depends(ai_picture), price=Depends(ai_picture_price)):
    """Нарисовать картинку поста или статьи по описанию клиента (publishing/pictures.py). Порядок как у /rewrite."""
    client_id, user_id = cur.client.id, cur.user.id
    if channel not in pictures.CHANNELS or _article(db, client_id, article_id) is None:
        return _error("not_found", 404)
    try:
        wish = pictures.Wish.of(body.style, body.scene) if body.ask is None else pictures.Wish.of(body.ask)
        rewrite.clean_ask(wish.style, limit=pictures.MAX_PART)
        if not pictures.available(db, client_id, now()):
            raise rewrite.RewriteError("rewrite_off")
        key = ai_gateway.open_key(db)
        db.commit()
        at = price(key)
        _hold_owner(db, cur)
        art = _article(db, client_id, article_id)
        if art is None:
            db.rollback()
            return _error("not_found", 404)
        job = pictures.start(db, art, channel, wish, at, saved=body.ask is None, user_id=user_id, now=now())
        db.commit()
    except rewrite.RewriteError as e:
        return _draft_error(db, e)
    except ai_gateway.Unavailable as e:
        db.rollback()
        log.warning("картинка недоступна: %s", e)
        return _error("rewrite_off", 503)
    got = pictures.run(key, job, draw)
    if got[1] == "access":
        ai_gateway.reject_key(db, key)
        db.commit()
    crosspost.lock_change(db, [client_id], user_id)
    art = _article(db, client_id, article_id)
    if art is None:
        db.rollback()
        return _error("not_found", 404)
    if not _may_edit(db, user_id, client_id):  # проект передали: расход пишем, картинку не ставим
        got = (None, "not_decidable", got[2])
    failed = pictures.finish(db, art, job, got, user_id=user_id, now=now())
    db.commit()
    if failed is not None:
        return _error(failed if failed == "not_decidable" else "picture_failed", 409)
    return _card(db, cur, art)


class PromptBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    style: StrictStr
    scene: StrictStr
    template: StrictStr | None = None  # какой шаблон ставят стилем площадки или снимают
    default: StrictBool | None = None  # шаблон и для остальных публикаций площадки; null: стиль площадки не трогать


@router.put("/{article_id}/announcements/{channel}/picture-prompt")
def put_picture_prompt(article_id: str, channel: str, body: PromptBody, cur: Current = Depends(post_editor),
                       db: Session = Depends(get_db)):
    """Сохранить промпт картинки публикации (pictures.save_prompt). Бесплатно: нейросеть не зовется."""
    if channel not in pictures.CHANNELS:
        return _error("not_found", 404)
    return _change_draft(db, cur, article_id, channel, lambda art: pictures.save_prompt(
        db, art, channel, body.style, body.scene, body.template, body.default, user_id=cur.user.id, now=now()))


class PictureChoice(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: StrictStr | None  # null: картинка, которая была до просьб клиента


@router.put("/{article_id}/announcements/{channel}/picture")
def put_picture(article_id: str, channel: str, body: PictureChoice, cur: Current = Depends(post_editor),
                db: Session = Depends(get_db)):
    if channel not in pictures.CHANNELS:
        return _error("not_found", 404)
    return _change_draft(db, cur, article_id, channel, lambda art: pictures.choose(
        db, art, channel, body.id, user_id=cur.user.id, now=now()))


@router.get("/{article_id}/pictures/{picture_id}")
def get_picture(article_id: str, picture_id: str, cur: Current = Depends(current), db: Session = Depends(get_db)):
    """Нарисованная картинка поста или статьи. `original`: обложка поста, которую рисует сервер."""
    art = _article(db, cur.client.id, article_id)
    row = pictures.find(db, art, picture_id) if art is not None else None
    if art is not None and picture_id == "original":
        return _image(pictures.original(db, art), "image/png")
    return _image(row.data if row is not None else None, "image/jpeg")


class TemplateBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: StrictStr
    text: StrictStr


@router.post("/{article_id}/picture-templates")
def save_template(article_id: str, body: TemplateBody, cur: Current = Depends(post_editor),
                  db: Session = Depends(get_db)):
    """Сохранить описание картинки под именем: оно видно у всех статей проекта. Ответ: карточка."""
    return _change_draft(db, cur, article_id, rewrite_site.CHANNEL, lambda art: pictures.save_template(
        db, art.client_id, body.name, body.text, user_id=cur.user.id, now=now()))


@router.delete("/{article_id}/picture-templates/{template_id}")
def delete_template(article_id: str, template_id: str, cur: Current = Depends(post_editor),
                    db: Session = Depends(get_db)):
    return _change_draft(db, cur, article_id, rewrite_site.CHANNEL, lambda art: pictures.delete_template(
        db, art.client_id, template_id, user_id=cur.user.id, now=now()))


class VersionBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: StrictStr


@router.put("/{article_id}/announcements/{channel}/version")
def put_version(article_id: str, channel: str, body: VersionBody, cur: Current = Depends(post_editor),
                db: Session = Depends(get_db)):
    """Вернуть прежнюю версию черновика."""
    return _change_draft(db, cur, article_id, channel, lambda art: rewrite.choose(
        db, art, channel, body.id, user_id=cur.user.id, now=now()))


class ApproveBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sha: StrictStr
    on: StrictBool = True


@router.put("/{article_id}/announcements/{channel}/approve")
def approve_draft(article_id: str, channel: str, body: ApproveBody, cur: Current = Depends(post_editor),
                  db: Session = Depends(get_db)):
    """Утвердить черновик, который менял клиент: без этого он не выйдет. on: false снимает согласие."""
    if channel == rewrite_site.CHANNEL:  # статью утверждает /decision
        return _error("not_found", 404)
    return _change_draft(db, cur, article_id, channel, lambda art: rewrite.approve(
        db, art, channel, body.sha, body.on, user_id=cur.user.id, now=now()))


class KeepBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sha: StrictStr


@router.put("/{article_id}/announcements/{channel}/keep")
def keep_draft(article_id: str, channel: str, body: KeepBody, cur: Current = Depends(post_editor),
               db: Session = Depends(get_db)):
    """Отклонить новый вариант: прежний текст возвращается и выходит, как вышел бы до просьбы."""
    return _change_draft(db, cur, article_id, channel, lambda art: rewrite.keep(
        db, art, channel, body.sha, user_id=cur.user.id, now=now()))


def _hold_owner(db: Session, cur: Current) -> None:
    """Человек, замок клиента (раньше чтения статьи: импорт и публикатор ждут решения), затем строка клиента."""
    crosspost.lock_change(db, [cur.client.id], cur.user.id)
    if not _may_edit(db, cur.user.id, cur.client.id):
        db.rollback()
        raise HTTPException(403, "owner_only")


def _change_draft(db: Session, cur: Current, article_id: str, channel: str, change):
    _hold_owner(db, cur)
    art = _article(db, cur.client.id, article_id)
    if art is None or channel not in DRAFTS:
        return _error("not_found", 404)
    try:
        change(art)
    except rewrite.RewriteError as e:
        return _draft_error(db, e)
    db.commit()
    return _card(db, cur, art)


@router.post("/{article_id}/announcements/{channel}/decline")
def decline_announcement(article_id: str, channel: str, cur: Current = Depends(post_editor),
                         db: Session = Depends(get_db)):
    """Не публиковать анонс этой статьи в канале. Доступно и на паузе: действие только убирает отправку."""
    content.lock_client(db, cur.client.id)  # раньше чтения статьи: импорт и публикатор ждут решения
    art = _article(db, cur.client.id, article_id)
    if art is None or channel not in crosspost.CHANNELS:
        return _error("not_found", 404)
    if not crosspost.decline(db, art, channel, user_id=cur.user.id, now=now()):
        db.rollback()
        return _error("not_decidable", 409)  # анонс уже отправляется или вышел
    db.commit()
    return _card(db, cur, art)
